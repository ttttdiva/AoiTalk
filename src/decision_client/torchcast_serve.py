"""Serving process for the shared standalone Torchcast runtime.

Run by ``torchcast_runtime.spawn_server`` with the interpreter recorded by
``setup`` (it must provide ``torch`` with CUDA and the packages the pinned
``torchcast_decision`` package imports). Takes ``serve.lock`` before touching the
GPU, so a second copy can never load, and exits after an idle period.
"""

from __future__ import annotations

import argparse
import hmac
import os
import secrets
import sys
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

from . import torchcast_prepare, torchcast_runtime
from .config import Settings
from .types import TORCHCAST_MODEL

MAX_BODY = 48_000


def authenticated_handler(upstream, key: str, touch):
    class Handler(upstream):
        def authorized(self) -> bool:
            if not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + key):
                self.fail(401, "unauthorized")
                return False
            return True

        def do_GET(self):  # noqa: N802
            if self.authorized():
                super().do_GET()

        def do_POST(self):  # noqa: N802
            if not self.authorized():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                length = 0
            if not 0 < length <= MAX_BODY:
                self.fail(413, "invalid request size")
                return
            touch()
            super().do_POST()

        def log_message(self, *args):  # never log request lines or bodies
            return

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="aoitalk_decision.torchcast_serve")
    parser.add_argument("--model-dir", type=Path, required=True)
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--idle-exit-s", type=float, default=1800.0)
    args = parser.parse_args(argv)
    settings = Settings.load(None, os.environ)
    lock = torchcast_runtime.ServeLock(torchcast_runtime.runtime_dir(settings))
    if not lock.acquire():
        print("Another process already serves the model.", flush=True)
        return 3
    pid = os.getpid()
    try:
        model_dir = args.model_dir.resolve()
        if not torchcast_prepare.installed(model_dir):
            print("Model is not installed. Run: python -m aoitalk_decision.torchcast setup", flush=True)
            return 2
        torchcast_prepare.verify_sources(model_dir)
        sys.path.insert(0, str(model_dir))
        import torch._dynamo  # noqa: F401 - surface a broken install once, before Transformers retries it
        from torchcast_decision.model import TorchcastDecision
        from torchcast_decision.server import SAMPLE_QUESTIONS, SAMPLE_STATE, make_handler

        engine = TorchcastDecision(
            str(model_dir), device="cuda", images=False,
            graphs=os.environ.get("TC_GRAPHS", "0") == "1", max_batch_tokens=8192,
        )
        engine.decide(SAMPLE_STATE, SAMPLE_QUESTIONS)
        if engine.graphs and engine.graph_check(SAMPLE_STATE, SAMPLE_QUESTIONS) > 0.02:
            engine.graphs = {}
        last = [time.monotonic()]
        key = secrets.token_urlsafe(32)
        handler = authenticated_handler(
            make_handler(engine, TORCHCAST_MODEL, engine.release_date), key,
            lambda: last.__setitem__(0, time.monotonic()),
        )
        server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
        url = f"http://127.0.0.1:{server.server_address[1]}"
        torchcast_runtime.publish(settings, url=url, key=key, owner="standalone", pid=pid)

        def idle_watch() -> None:
            while args.idle_exit_s > 0:
                time.sleep(15)
                if time.monotonic() - last[0] > args.idle_exit_s:
                    server.shutdown()
                    return

        threading.Thread(target=idle_watch, daemon=True).start()
        print(f"Ready: {TORCHCAST_MODEL}", flush=True)
        server.serve_forever()
        return 0
    finally:
        torchcast_runtime.withdraw(settings, pid=pid)
        lock.release()


if __name__ == "__main__":
    raise SystemExit(main())
