"""Strict nvidia-smi GPU UUID and per-process memory observations."""

import subprocess


def _command(args):
    return subprocess.run(
        args,
        capture_output=True,
        text=True,
        timeout=2,
        check=True,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    ).stdout


def process_allocations(command=None):
    command = command or _command
    device_output = command(
        ["nvidia-smi", "--query-gpu=index,uuid", "--format=csv,noheader,nounits"]
    )
    process_output = command(
        [
            "nvidia-smi",
            "--query-compute-apps=gpu_uuid,pid,used_gpu_memory",
            "--format=csv,noheader,nounits",
        ]
    )
    devices = {}
    for line in device_output.splitlines():
        index, uuid = (part.strip() for part in line.split(","))
        if (
            not index.isdigit()
            or not uuid
            or uuid in devices
            or int(index) in devices.values()
        ):
            raise ValueError("ambiguous GPU identity")
        devices[uuid] = int(index)
    allocations = {}
    unknown = set()
    for line in process_output.splitlines():
        uuid, pid, mb = (part.strip() for part in line.split(","))
        if not pid.isdigit() or not uuid:
            raise ValueError("invalid GPU process identity")
        key = (uuid, int(pid))
        if not mb.isdigit() or int(mb) <= 0 or key in allocations:
            unknown.add(key)
            allocations.pop(key, None)
        elif key not in unknown:
            allocations[key] = int(mb)
    return devices, allocations
