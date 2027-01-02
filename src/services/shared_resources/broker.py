"""Read-only correlation of broker incarnations and measured GPU allocations."""

import logging

import psutil

from src.services.gpu_trial_ports import ManagedBrokerPort
from src.shared_local_runtime.client import Client
from .gpu_observation import process_allocations

log = logging.getLogger(__name__)


class BrokerObservation:
    def __init__(self, *, status=None, command=None, created=None):
        if status is None:
            client = Client(autostart=False)
            status = ManagedBrokerPort(client_factory=lambda: client)._read_status
        self.status = status
        self.command = command
        self.created = created or (lambda pid: psutil.Process(pid).create_time())

    def observe(self):
        try:
            before = self.status()
            devices, allocations = process_allocations(self.command)
            after = self.status()
            result = {f"gpu:{index}": [] for index in devices.values()}
            if not before.get("broker_id") or before.get("broker_id") != after.get(
                "broker_id"
            ):
                return result

            def identity(row):
                return (
                    row.get("profile_id"),
                    row.get("pid"),
                    row.get("create_time"),
                    row.get("launch_fingerprint"),
                )

            later = {
                identity(row) for row in after.get("runtimes", []) if row.get("running")
            }
            candidates = [
                row
                for row in before.get("runtimes", [])
                if row.get("running") and identity(row) in later
            ]
            for row in candidates:
                profile, pid, created, fingerprint = identity(row)
                if (
                    not isinstance(profile, str)
                    or not profile
                    or not isinstance(fingerprint, str)
                    or not fingerprint
                    or not isinstance(pid, int)
                    or isinstance(pid, bool)
                    or pid <= 0
                    or not isinstance(created, (int, float))
                ):
                    continue
                if sum(1 for other in candidates if other.get("pid") == pid) != 1:
                    continue
                try:
                    if self.created(pid) != created:
                        continue
                    matches = [
                        (uuid, mb)
                        for (uuid, process), mb in allocations.items()
                        if process == pid and uuid in devices
                    ]
                    if self.created(pid) != created:
                        continue
                except (psutil.Error, OSError):
                    continue
                for uuid, mb in matches:
                    resident = {"profile": profile, "fingerprint": fingerprint, "mb": mb,
                                "broker_id": before["broker_id"]}
                    later_row = next(other for other in after.get("runtimes", [])
                                     if identity(other) == identity(row) and other.get("running"))
                    if isinstance(row.get("holders"), list) and isinstance(later_row.get("holders"), list):
                        holders = [h for h in [*row["holders"], *later_row["holders"]]
                                   if isinstance(h, dict) and h.get("kind") == "generation"]
                        resident["generation_digests"] = list(dict.fromkeys(h.get("acq") for h in holders))
                    counts = (row.get("generations"), later_row.get("generations"))
                    if all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in counts):
                        resident["generations"] = max(counts)
                    if row.get("model") and any(
                        identity(other) == identity(row) and other.get("model") == row["model"]
                        for other in after.get("runtimes", [])
                    ):
                        resident["model"] = row["model"]
                    result[f"gpu:{devices[uuid]}"].append(resident)
            return result
        except Exception:
            log.debug("Broker GPU observation unavailable", exc_info=True)
            return {}
