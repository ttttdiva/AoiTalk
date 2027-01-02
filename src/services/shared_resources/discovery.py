"""Best-effort, read-only discovery for the durable resource ledger."""

import asyncio
import hashlib
import logging
import os
import socket
import subprocess
from pathlib import Path
from datetime import datetime, timedelta

from sqlalchemy import or_, select
from src.runtime_paths import HOME_ROOT, SOURCE_ROOT
from src.memory.models.shared_resources import Resource, ResourceRequest
from .runtime import SharedResourceRuntime
from .broker import BrokerObservation
from .targets import vm_rows
from . import registration_details
from .device_specs import host_observation, phone_observation
from .pc_resources import pc_rows
from .ticket_link import GENERATION

log = logging.getLogger(__name__)
#: nvidia-smi reports the load of the time just before it was asked.
_GPU_WINDOW = timedelta(seconds=2)


def _command(args):
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=5 if args[3:4] == ["shell"] else 2,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def _adb_running():
    try:
        with socket.create_connection(("127.0.0.1", 5037), timeout=0.2):
            return True
    except OSError:
        return False


def _resolve_adb():
    """Resolve only operator-controlled locations, never a command or workspace path."""
    candidates = []
    executable = "adb.exe" if os.name == "nt" else "adb"
    for key in ("ANDROID_SDK_ROOT", "ANDROID_HOME"):
        root = os.environ.get(key, "")
        if root and os.path.isabs(root):
            candidates.append(Path(root) / "platform-tools" / executable)
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA", "")
        if root and os.path.isabs(root):
            candidates.append(Path(root) / "Android" / "Sdk" / "platform-tools" / executable)
    else:
        for directory in os.environ.get("PATH", "").split(os.pathsep):
            if directory and os.path.isabs(directory):
                candidates.append(Path(directory) / executable)
    excluded = (Path.cwd().resolve(), HOME_ROOT, SOURCE_ROOT)
    for candidate in candidates:
        try:
            path = candidate.resolve(strict=True)
            if any(path == root or root in path.parents for root in excluded):
                continue
            if path.is_file() and os.access(path, os.X_OK):
                return str(path)
        except OSError:
            continue
    return None


#: Idle desktop load that still counts as a free machine.
UTILIZATION_NOISE_PERCENT = 30


class ResourceDiscovery:
    def __init__(self, session_factory, config=None, *, runtime=None, interval=30):
        self.runtime = runtime or SharedResourceRuntime(
            session_factory,
            config=config,
        )
        self.config = config
        self.interval = interval
        self._lock = asyncio.Lock()
        self._task = None
        self._complete_kinds = set()
        self.observer = BrokerObservation()

    def collect(self):
        rows = []
        complete = set()
        try:
            import psutil

            cores = psutil.cpu_count(logical=True)
            usage = psutil.cpu_percent(interval=0.1)
            if cores and usage is not None:
                slots = float(cores)
                rows.append(
                    dict(
                        id="cpu:local",
                        kind="cpu",
                        name="CPU",
                        mode="capacity",
                        slots=slots,
                        vram_mb=0,
                        snapshot={
                            "utilization": usage,
                            "admission_free_slots": slots if usage <= UTILIZATION_NOISE_PERCENT else slots * max(0, min(100, 100 - usage)) / 100,
                            "free_slots": max(
                                0, slots * max(0, min(100, 100 - usage)) / 100
                            ),
                        },
                    )
                )
                complete.add("cpu")
                try:
                    rows[-1]["snapshot"]["specs"] = host_observation()
                except Exception:
                    log.debug("Host specifications unavailable", exc_info=True)
        except Exception:
            log.warning("CPU discovery failed", exc_info=True)
        try:
            output = _command(
                [
                    "nvidia-smi",
                    "--query-gpu=index,name,memory.total,memory.free,utilization.gpu",
                    "--format=csv,noheader,nounits",
                ]
            )
            self._gpu_at = datetime.utcnow()
            gpu_rows = []
            for line in output.splitlines():
                index, name, total, free, usage = [x.strip() for x in line.split(",")]
                total, free, usage = int(total), int(free), float(usage)
                slots = 1.0
                gpu_rows.append(
                    dict(
                        id=f"gpu:{index}",
                        kind="gpu",
                        name=name,
                        mode="capacity",
                        slots=slots,
                        vram_mb=total,
                        snapshot={
                            "free_vram_mb": free,
                            "utilization": usage,
                            "admission_free_slots": slots if usage <= UTILIZATION_NOISE_PERCENT else slots * max(0, min(100, 100 - usage)) / 100,
                            "free_slots": max(
                                0, slots * max(0, min(100, 100 - usage)) / 100
                            ),
                        },
                    )
                )
            rows.extend(gpu_rows)
            complete.add("gpu")
        except Exception:
            log.debug("GPU discovery unavailable", exc_info=True)
        rows.extend(pc_rows(self.config))
        complete.update({"ram", "desktop", "browser"})
        rows.extend(vm_rows(self.config))
        complete.add("vm")
        # A failed or stopped daemon is a complete offline observation.
        complete.add("device")
        observed = {}
        adb = _resolve_adb()
        if adb and _adb_running():
            try:
                for line in _command([adb, "devices", "-l"]).splitlines()[1:]:
                    parts = line.split()
                    if len(parts) >= 2:
                        attributes = dict(part.split(":", 1) for part in parts[2:] if ":" in part)
                        observed[parts[0]] = (parts[1], attributes.get("model"))
            except Exception:
                log.debug("Device discovery unavailable", exc_info=True)
        # One phone is often listed twice (an IP:port connection and its mDNS
        # name).  Keep one entry per hardware serial, or two Jobs could hold
        # "two" devices that are the same phone.
        seen_hardware = set()
        probes = {}
        for transport_id in sorted(observed):
            state, model = observed[transport_id]
            if state != "device":
                continue
            try:
                hardware, specs = phone_observation(adb, transport_id, _command)
                if not hardware or transport_id.startswith("emulator-"):
                    serial = _command([adb, "-s", transport_id, "get-serialno"]).strip()
                    hardware = hashlib.sha256((serial or transport_id).encode()).hexdigest()
            except Exception:
                # A transport listed by the daemon can have stopped responding.
                observed[transport_id] = ("unresponsive", model)
                continue
            if hardware in seen_hardware:
                del observed[transport_id]
            else:
                probes[transport_id] = (hardware, specs)
                seen_hardware.add(hardware)
        # An "emulator-NNNN" that is not online is another program listening on a
        # local adb port (not a phone).
        for transport_id, (state, _model) in list(observed.items()):
            if transport_id.startswith("emulator-") and state != "device":
                del observed[transport_id]
        for serial, (state, model) in observed.items():
            online = state == "device"
            hardware, specs = probes.get(serial, (None, {}))
            rows.append(
                dict(
                    id=f"device:{serial}", kind="device",
                    name=model or serial,
                    mode="exclusive", slots=1, vram_mb=0,
                    details={"hardware_digest": hardware} if hardware else {},
                    snapshot={"serial": serial, "online": online, "authorized": online,
                              "offline": not online, "adb_state": state, "specs": specs},
                )
            )
        self._complete_kinds = complete
        return rows

    async def refresh(self):
        async with self._lock:
            self._complete_kinds = {"cpu", "gpu", "device"}
            self._gpu_at = observed_at = datetime.utcnow()
            rows = await asyncio.to_thread(self.collect)
            residents = await asyncio.to_thread(self.observer.observe)
            for row in rows:
                if row["kind"] == "gpu":
                    row["snapshot"]["resident_models"] = residents.get(row["id"], [])
                    # Utilization is a momentary sample, and can be zero while a
                    # broker generation holds its ticket (e.g. between batches).
                    # Correlation is resolved under the ledger lock below.
            ids = {row["id"] for row in rows}
            async with self.runtime._session() as session:
                await self.runtime.service._lock(session)
                from .projection import _resource_filter
                active = (await session.scalars(select(ResourceRequest).where(
                    ResourceRequest.state.in_(("held", "confirming"))))).all()
                # What the GPU did for our own answer while it was measured says nothing about the time after
                # that answer. Taken as foreign load, it would hold the next one back until the next look.
                answers = (await session.scalars(select(ResourceRequest).where(
                    ResourceRequest.id.startswith(GENERATION, autoescape=True), ResourceRequest.acquired_at < self._gpu_at,
                    or_(ResourceRequest.released_at.is_(None), ResourceRequest.released_at > self._gpu_at - _GPU_WINDOW)))).all()
                own = {need.get("resource_id") for request in answers for need in request.needs}
                for item in rows:
                    if item["kind"] != "gpu":
                        continue
                    if item["id"] in own:
                        item["snapshot"]["admission_free_slots"] = item["slots"]
                    accounted = {}
                    observed = 0
                    for model in item["snapshot"].get("resident_models", []):
                        digests = model.get("generation_digests")
                        if digests is None:
                            observed += model.get("generations", 0)
                            continue
                        observed += max(len(digests), model.get("generations", 0))
                        for digest in digests:
                            matches = [request for request in active
                                if (request.evidence or {}).get("broker_acquisition") ==
                                   {"epoch": model.get("broker_id"), "digest": digest}
                                and any(n.get("resource_id") == item["id"] for n in request.needs)]
                            if digest and len(matches) == 1:
                                accounted[matches[0].id] = {"slots": 1}
                    free = item["snapshot"].get("free_slots")
                    if isinstance(free, (int, float)) and not isinstance(free, bool):
                        item["snapshot"]["broker_generation_slots"] = observed
                    item["snapshot"]["accounted_grants"] = accounted
                existing = (await session.scalars(select(Resource))).all()
                by_id = {row.id: row for row in existing}
                # A wireless reconnect may change the transport id while a Job
                # still holds its old alias. Do not lend the same phone twice.
                held_devices = {
                    need["resource_id"] for request in active for need in request.needs
                    if need["resource_id"].startswith("device:")
                }
                blocked_hardware = {
                    row.id: (row.details or {}).get("hardware_digest")
                    for row in existing if row.kind == "device"
                    and (row.id in held_devices or (row.details or {}).get("paused"))
                }
                for item in rows:
                    resource = by_id.get(item["id"])
                    if resource is None:
                        resource = Resource(id=item["id"])
                        session.add(resource)
                    elif resource.snapshot_at and resource.snapshot_at > observed_at:
                        continue
                    for key in ("kind", "name", "mode", "slots", "vram_mb"):
                        setattr(resource, key, item[key])
                    details = dict(item.get("details") or {})
                    if resource.kind == "device":
                        hardware = details.get("hardware_digest") or (resource.details or {}).get("hardware_digest")
                        if hardware:
                            details["hardware_digest"] = hardware
                            if any(rid != resource.id and digest == hardware for rid, digest in blocked_hardware.items()):
                                item["snapshot"].update(online=False, offline=True, adb_state="alias_blocked")
                    resource.details = registration_details(resource, details)
                    previous = resource.snapshot if isinstance(resource.snapshot, dict) else {}
                    if (resource.kind == "device" and previous.get("adb_state") == "unauthorized"
                            and item["snapshot"].get("online") is not True):
                        item["snapshot"]["adb_state"] = "unauthorized"
                    resource.snapshot = item["snapshot"]
                    resource.snapshot_at = observed_at
                for resource in list(existing):
                    # A not-online "emulator-NNNN" is another program on a local adb port,
                    # not a phone.  Drop its row unless a request ever named it.
                    if (resource.kind == "device" and resource.id.startswith("device:emulator-")
                            and resource.id not in ids):
                        # Keep historical references, without materializing the entire
                        # request ledger under the scheduler's transaction lock.
                        reference = await session.scalar(
                            select(ResourceRequest.id).where(_resource_filter(session, resource.id)).limit(1)
                        )
                        if reference is None:
                            await session.delete(resource)
                            existing.remove(resource)
                for resource in existing:
                    if (
                        resource.kind in self._complete_kinds
                        and resource.id not in ids
                        and (
                            not resource.snapshot_at
                            or resource.snapshot_at <= observed_at
                        )
                    ):
                        previous = resource.snapshot if isinstance(resource.snapshot, dict) else {}
                        resource.snapshot = {"offline": True}
                        if resource.kind == "device" and previous.get("adb_state") == "unauthorized":
                            resource.snapshot["adb_state"] = "unauthorized"
                        resource.snapshot_at = observed_at
                await session.flush()
                await self.runtime.service._schedule(session)
                await session.commit()

    async def _run(self):
        while True:
            await asyncio.sleep(self.interval)
            try:
                await self.refresh()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Shared resource discovery failed")

    async def start(self):
        if self._task is None or self._task.done():
            try:
                await self.refresh()
            except Exception:
                log.exception("Initial shared resource discovery failed")
            await self.runtime.start()
            self._task = asyncio.create_task(
                self._run(), name="shared-resource-discovery"
            )

    async def stop(self):
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self.runtime.stop()
