"""Entry point of the Windows AoiTalk Service Supervisor.

The supervisor itself (service state machine, Job Objects, readiness,
``status.json`` / ``start-backend.json`` and the start requests) is the Rust
binary ``aoitalk-supervisor`` in ``apps/supervisor``. The scheduled task and
``run.bat`` keep calling this file; it forwards those commands to the binary.

Python keeps only what still needs Python:

* ``OPEN`` / ``ps`` / ``HIDDEN`` / ``listener_owned`` for
  ``scripts/restart_aoitalk.py`` (psutil-based ownership check of its own
  ``main.py`` tree);
* ``read_json`` / ``load_config`` / ``CONFIG`` / ``POWERSHELL`` for
  ``scripts/setup_native.py`` and ``--is-configured`` (``run.bat`` must not fall
  back to a direct start when only the binary is missing);
* ``--graceful-backend-stop``, which needs the plugin's authenticated
  management session (``aoitalk_plugin.aoitalk_manage``);
* ``--child``, the stdlib-only bootstrap launched by a supervisor generation
  that was started before the switch to the binary. It is removed once no
  Python supervisor generation can still be running.

Module-level imports stay in the standard library: ``--child`` runs on the base
interpreter before the venv is involved.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import urllib.request
import uuid
from ipaddress import IPv4Address

if __name__ == "__main__" and "--is-configured" not in sys.argv:
    # The scheduled task and 85 enter through home. Resolve the selected
    # controller without taking the restart lock: it is waiting for this wake.
    import runpy
    from runtime_snapshot import selected_source

    try:
        source = selected_source(Path(__file__).resolve().parents[1])
    except (OSError, ValueError, KeyError, TypeError):
        sys.exit("Supervisor の起動ソースを確認できません。")
    sys.path[0] = str(source)
    sys.exit(runpy.run_path(str(source / "scripts/windows_supervisor.py"))["main"]())

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from scripts import native_bins  # noqa: E402
from src.runtime_paths import HOME_ROOT as ROOT  # noqa: E402

STATE = Path(os.environ.get("LOCALAPPDATA", str(ROOT))) / "AoiTalk" / "supervisor"
CONFIG = STATE / "settings.json"
NAMES = ("Backend", "Gemini", "Worker", "SearXNG", "Plugin")
TASK = "AoiTalk"
FALLBACK_TASK = "AoiTalk - Service Supervisor"
PYTHON = ROOT / "venv" / "Scripts" / "python.exe"
POWERSHELL = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
HIDDEN = getattr(subprocess, "CREATE_NO_WINDOW", 0)


class _ExactProbe(urllib.request.HTTPRedirectHandler):
    """A login redirect or another listener cannot satisfy a probe."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPEN = urllib.request.build_opener(urllib.request.ProxyHandler({}), _ExactProbe())


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return None


def load_config(path=CONFIG):
    config = read_json(path)
    if not isinstance(config, dict) or config.get("schema") != 1:
        raise ValueError("Unified supervisor settings are not installed")
    if Path(config["root"]).resolve() != ROOT.resolve():
        raise ValueError("Unified supervisor settings belong to another checkout")
    for key in ("gemini_port", "worker_port", "searxng_port", "backend_port", "frontend_port"):
        if type(config[key]) is not int or not 1 <= config[key] <= 65535:
            raise ValueError(f"Invalid port: {key}")
    if len({config[k] for k in ("gemini_port", "worker_port", "searxng_port", "backend_port", "frontend_port")}) != 5:
        raise ValueError("Duplicate configured ports")
    for key in ("gateway_root", "gemini_state_root", "public_origin"):
        if not isinstance(config[key], str) or not config[key]:
            raise ValueError(f"Invalid {key}")
    if not Path(config["gateway_root"]).is_absolute() or not Path(config["gemini_state_root"]).is_absolute():
        raise ValueError("Gateway paths must be absolute")
    if not re.fullmatch(r"https://[A-Za-z0-9.-]+(?::[0-9]+)?", config["public_origin"]):
        raise ValueError("Invalid HTTPS public origin")
    if config.get("task_name", TASK) not in (TASK, FALLBACK_TASK):
        raise ValueError("Invalid supervisor task name")
    return config


def ps(script, *arguments):
    return [str(POWERSHELL), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), *map(str, arguments)]


def command_for(name, config):
    if name == "Backend":
        return ps(
            ROOT / "scripts" / "start_aoitalk_native.ps1", "-UnifiedConsole",
            "-BackendPort", config["backend_port"], "-FrontendPort", config["frontend_port"],
        )
    if name in ("Gemini", "Worker"):
        args = ["-Service", name.lower(), "-Port", config[name.lower() + "_port"], "-GatewayRoot", config["gateway_root"]]
        if name == "Gemini":
            args += ["-StateRoot", config["gemini_state_root"], "-PublicOrigin", config["public_origin"]]
        return ps(ROOT / "scripts" / "start_aoitalk_gateway_http.ps1", *args)
    if name == "SearXNG":
        return ps(ROOT / "scripts" / "start_searxng.ps1")
    if name == "Plugin":
        return ps(ROOT / "plugins" / "AoiTalk_Plugin" / "scripts" / "connect_tunnel.ps1", "-Watch")
    raise ValueError(name)


def _may_serve_loopback(address):
    # Probes use 127.0.0.1. A separate LAN address may serve the same port.
    # Keep wildcard, IPv6 and unknown owners in scope.
    try:
        ip = IPv4Address(getattr(address, "ip", None))
    except ValueError:
        return True
    return ip.is_loopback or ip.is_unspecified


def listener_owned(port, child):
    """Whether the only local listener on ``port`` belongs to ``child.owns_pid``."""
    import psutil
    if child is None:
        return False
    try:
        owners = {c.pid for c in psutil.net_connections(kind="tcp") if
                  c.status == psutil.CONN_LISTEN and c.laddr.port == port and _may_serve_loopback(c.laddr)}
        return len(owners) == 1 and None not in owners and child.owns_pid(next(iter(owners)))
    except (psutil.Error, OSError):
        return False


def child_main(args):
    # Bootstrap of a Python supervisor generation started before the switch:
    # nothing external runs before that supervisor has enrolled this PID.
    if sys.stdin.buffer.readline() != b"GO\n":
        return 2
    if args.smoke_child:
        print("supervisor smoke: child gate opened", flush=True)
        return 0
    config = load_config(args.config)
    if args.child == "Backend":
        gate = subprocess.run(
            [str(PYTHON), str(ROOT / "scripts" / "windows_startup_gate.py"), "--prepare-only"],
            cwd=str(ROOT), stdin=subprocess.DEVNULL, creationflags=HIDDEN,
        )
        if gate.returncode:
            return gate.returncode
    return subprocess.call(
        command_for(args.child, config), cwd=str(ROOT),
        stdin=subprocess.DEVNULL, creationflags=HIDDEN,
    )


def graceful_backend_stop():
    import asyncio
    from scripts import restart_aoitalk as restart
    from aoitalk_plugin import aoitalk_manage
    health = restart.health()
    if not health:
        return 1

    async def stop(client):
        response = await client.http.post("/api/admin/shutdown", json={
            "expected_boot_id": health["boot_id"], "operation_id": "supervisor-stop-" + str(uuid.uuid4())})
        return response.status_code == 200 and response.json().get("success") is True

    try:
        return 0 if asyncio.run(aoitalk_manage._session(stop)) else 1
    except Exception:
        return 1


def supervisor_exe():
    """The ``aoitalk-supervisor.exe`` built from the selected commit."""
    return native_bins.resolve(ROOT, "aoitalk-supervisor.exe")


def delegate(arguments):
    """Run ``aoitalk-supervisor`` in this console and return its exit code."""
    try:
        exe = supervisor_exe()
    except native_bins.BinaryError as exc:
        print(f"aoitalk-supervisor: {exc}", file=sys.stderr)
        return 1
    process = subprocess.Popen([str(exe), "--root", str(ROOT), *map(str, arguments)], cwd=str(ROOT))
    while True:
        try:
            return process.wait()
        except KeyboardInterrupt:
            # The binary shares this console and owns the graceful stop; it
            # may decline it and keep running.
            continue


def request_backend(wait_for_exit=False):
    """Ask the running (or scheduled) supervisor to start Backend."""
    return delegate(["--request-backend", *(["--wait-backend-exit"] if wait_for_exit else [])])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--request-backend", action="store_true")
    parser.add_argument("--graceful-backend-stop", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--wait-backend-exit", action="store_true")
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--is-configured", action="store_true")
    parser.add_argument("--smoke-test", action="store_true")
    parser.add_argument("--child", choices=NAMES)
    parser.add_argument("--smoke-child", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.child:
        args.config = args.config or CONFIG
        return child_main(args)
    if args.graceful_backend_stop:
        return graceful_backend_stop()
    if args.is_configured:
        try:
            load_config(args.config or CONFIG)
            return 0
        except (ValueError, KeyError, OSError):
            return 1
    forwarded = ["--config", args.config] if args.config else []
    if args.request_backend:
        forwarded.append("--request-backend")
        if args.wait_backend_exit:
            forwarded.append("--wait-backend-exit")
    elif args.check_config:
        forwarded.append("--check-config")
    elif args.smoke_test:
        forwarded.append("--smoke-test")
    return delegate(forwarded)


if __name__ == "__main__":
    raise SystemExit(main())
