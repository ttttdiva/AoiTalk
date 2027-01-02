"""CLI: ``python -m aoitalk_decision call|status|vendor|torchcast``."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from . import __version__
from .client import DecisionClient


def _config(path: str | None) -> Any:
    if not path:
        return None
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "vendor":
        from .vendor import main as vendor_main

        return vendor_main(argv[1:])
    if argv and argv[0] == "torchcast":
        from .torchcast import main as torchcast_main

        return torchcast_main(argv[1:])
    parser = argparse.ArgumentParser(prog="aoitalk_decision")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    call = sub.add_parser("call", help="stdin JSON {state, questions, timeout_s} -> stdout Decision JSON")
    call.add_argument("--app", required=True)
    call.add_argument("--purpose", required=True)
    call.add_argument("--config", help="JSON file with the decision settings")
    status = sub.add_parser("status", help="route readiness without exposing keys")
    status.add_argument("--app", default="cli")
    status.add_argument("--config")
    args = parser.parse_args(argv)
    try:
        client = DecisionClient(args.app, _config(args.config))
    except (OSError, ValueError):
        print(json.dumps({"status": "invalid", "reason_code": "bad_arguments"}))
        return 0
    if args.command == "status":
        print(json.dumps(client.status(), ensure_ascii=False, indent=2))
        return 0
    try:
        request = json.load(sys.stdin)
        state, questions = request["state"], request["questions"]
        timeout = request.get("timeout_s", 12.0)
    except (ValueError, KeyError, TypeError):
        print(json.dumps({"status": "invalid", "reason_code": "bad_request_json"}))
        return 0
    decision = client.evaluate_sync(args.purpose, state, questions, timeout_s=timeout, request_id=request.get("request_id"))
    print(json.dumps(decision.to_dict(), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
