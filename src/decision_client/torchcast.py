"""``python -m aoitalk_decision.torchcast setup|serve|status|stop``.

Standalone setup of the local Torchcast Decision 4B runtime. No AoiTalk tree is
needed. ``setup`` verifies (or downloads) the pinned model and records the model
directory and the interpreter that will serve it; after that the client starts
the runtime on demand and every application of this user shares that one process.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from . import torchcast_prepare, torchcast_runtime
from .config import Settings

_PROBE = (
    "import torch, transformers, fla;"
    "import sys;sys.exit(0 if torch.cuda.is_available() else 4)"
)


def _settings() -> Settings:
    return Settings.load(None, os.environ)


def _probe(python: str) -> str:
    """'' when the interpreter can serve, otherwise a stable reason."""
    try:
        result = subprocess.run(
            [python, "-c", _PROBE], capture_output=True, timeout=300, check=False,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "python_unusable"
    if result.returncode == 4:
        return "cuda_unavailable"
    return "" if result.returncode == 0 else "packages_missing"


def setup(args: argparse.Namespace) -> int:
    settings = _settings()
    model_dir = Path(args.model_dir).resolve()
    python = str(Path(args.python).resolve()) if args.python else sys.executable
    try:
        torchcast_prepare.prepare(model_dir, progress=lambda name: print(f"fetch {name}", flush=True))
        if args.full_verify:
            torchcast_prepare.verify(model_dir)
    except torchcast_prepare.PrepareError as exc:
        print(json.dumps({"status": "failed", "reason_code": exc.code}))
        return 1
    reason = "" if args.skip_python_check else _probe(python)
    directory = torchcast_runtime.runtime_dir(settings)
    directory.mkdir(parents=True, exist_ok=True)
    torchcast_runtime._atomic(
        directory / torchcast_runtime.SETUP_FILE,
        json.dumps({"contract": 1, "model_dir": str(model_dir), "python": python}),
    )
    print(json.dumps({
        "status": "ok" if not reason else "model_ready_python_not_ready",
        "reason_code": reason, "revision": torchcast_prepare.REVISION,
    }))
    return 0 if not reason else 1


def serve(args: argparse.Namespace) -> int:
    settings = _settings()
    recorded = torchcast_runtime.read_setup(settings)
    if recorded is None:
        print(json.dumps({"status": "failed", "reason_code": "not_set_up"}))
        return 1
    if args.foreground:
        from . import torchcast_serve

        return torchcast_serve.main(["--model-dir", recorded["model_dir"], "--idle-exit-s", str(args.idle_exit_s)])
    if torchcast_runtime.served_by_someone(settings):
        print(json.dumps({"status": "ok", "reason_code": "already_served"}))
        return 0
    torchcast_runtime.spawn_server(settings, recorded, idle_exit_s=args.idle_exit_s)
    runtime = torchcast_runtime.ensure_running(settings, deadline_s=args.wait_s) if args.wait_s > 0 else None
    print(json.dumps({"status": "ok", "reason_code": "running" if runtime else "starting"}))
    return 0


def status(_: argparse.Namespace) -> int:
    settings = _settings()
    runtime = torchcast_runtime.read_descriptor(settings)
    print(json.dumps({
        "set_up": torchcast_runtime.read_setup(settings) is not None,
        "served": torchcast_runtime.served_by_someone(settings),
        "owner": runtime.owner if runtime else "",
        "running": bool(runtime and torchcast_runtime.is_running(runtime)),
    }))
    return 0


def stop(_: argparse.Namespace) -> int:
    settings = _settings()
    runtime = torchcast_runtime.read_descriptor(settings)
    if runtime is None or not torchcast_runtime.served_by_someone(settings):
        print(json.dumps({"status": "ok", "reason_code": "not_running"}))
        return 0
    if runtime.owner != "standalone" or runtime.pid <= 0:
        # 41 owns its own child; stop it from AoiTalk, never from here.
        print(json.dumps({"status": "failed", "reason_code": "owned_by_" + runtime.owner}))
        return 1
    try:
        os.kill(runtime.pid, signal.SIGTERM)
    except OSError:
        print(json.dumps({"status": "failed", "reason_code": "stop_failed"}))
        return 1
    torchcast_runtime.withdraw(settings, pid=runtime.pid)
    print(json.dumps({"status": "ok", "reason_code": "stopped"}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aoitalk_decision.torchcast")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("setup", help="verify or download the pinned model and record how to serve it")
    p.add_argument("--model-dir", required=True)
    p.add_argument("--python", help="interpreter with torch (CUDA), transformers and fla; default: this one")
    p.add_argument("--full-verify", action="store_true", help="re-hash the weights of an existing install")
    p.add_argument("--skip-python-check", action="store_true")
    p.set_defaults(run=setup)
    p = sub.add_parser("serve", help="start the shared runtime (no-op when someone already serves it)")
    p.add_argument("--foreground", action="store_true")
    p.add_argument("--idle-exit-s", type=float, default=1800.0)
    p.add_argument("--wait-s", type=float, default=0.0)
    p.set_defaults(run=serve)
    sub.add_parser("status").set_defaults(run=status)
    sub.add_parser("stop").set_defaults(run=stop)
    args = parser.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    raise SystemExit(main())
