"""AoiTalk-owned Gateway orchestration entry point."""
from pathlib import Path
import os
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.runtime_paths import HOME_ROOT
sys.path.insert(0, os.environ.get("HOME_MCP_GATEWAY_ROOT", str(HOME_ROOT.parent / "80_HomeMCPGateway")))
import argparse
import json
from src.jobs.gateway_orchestration.guard import job_steer, job_steer_status

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="AoiTalk dispatcher-guarded Gateway steer")
    sub = parser.add_subparsers(dest="action", required=True)
    send = sub.add_parser("send")
    send.add_argument("job_id")
    send.add_argument("expected_turn_id")
    send.add_argument("idempotency_key")
    send.add_argument("text")
    status = sub.add_parser("status")
    status.add_argument("job_id")
    status.add_argument("idempotency_key")
    args = parser.parse_args()
    result = (job_steer(args.job_id, args.expected_turn_id, args.text, args.idempotency_key)
              if args.action == "send" else job_steer_status(args.job_id, args.idempotency_key))
    print(json.dumps(result, ensure_ascii=False))
