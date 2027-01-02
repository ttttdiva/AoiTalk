"""Explicit, quota-aware benchmark evidence workflow; does not dispatch models.

Use the generated synthetic prompt in the actual configured harness. Record
the resulting persisted Job attempt, or an explicitly unverified transcript.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import sys
from uuid import UUID

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv
from src.jobs import model_benchmarks as bench
from src.jobs import model_ledger


def live_config():
    from src.memory.database import get_database_manager
    from src.app_config_store import load_app_config_sync

    if not asyncio.run(get_database_manager().initialize(max_retries=1)):
        raise RuntimeError("database initialization failed")
    return load_app_config_sync()


def print_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False))


def prepare(args, store):
    cfg = live_config()
    row = next((r for r in model_ledger.ledger(cfg) if r.id == args.ledger_id), None)
    if row is None:
        raise ValueError("register the concrete ledger row before preparing a benchmark")
    route = bench.route_identity(row, cfg)
    if (row.cost_tier == "prepaid" or row.route.get("billing") == "paid") and not args.allow_paid:
        raise ValueError("paid route; explicit operator permission is required to prepare this route")
    use = args.use
    baseline = row.score
    manifest = store.prepare(
        ledger_id=row.id, model_group=row.model_id, route=route,
        use=use, baseline=baseline, anchor=args.anchor,
        max_tokens=args.max_tokens, revision=args.revision,
    )
    out = {key: manifest[key] for key in (
        "id", "ledger_id", "use", "route", "baseline", "anchor", "suite_id",
        "version", "suite_hash", "model_revision", "prompt", "prompt_hash", "max_tokens",
    )}
    out["instructions"] = (
        "Run once using the exact route in an isolated synthetic evaluation session with no tools or "
        "workspace access. Preserve the actual Job attempt ID. Normal admission, quota, billing and "
        "concurrency checks still apply. Do not substitute another model or reveal the answer bank. "
        "This command has not dispatched a model."
    )
    if args.owner_agent_id:
        # This is a proposed ordinary Job payload, not a dispatch. The caller
        # must use an authorized evaluation-only agent and existing Job API.
        out["job_payload"] = {
            "owner_agent_id": str(UUID(args.owner_agent_id)),
            "title": "Model benchmark " + manifest["id"],
            "goal": manifest["prompt"],
            "difficulty": "standard",
            "budget": {"require_review": False, "max_tokens": manifest["max_tokens"],
                       "max_wall_seconds": 1800},
            "initial_steps": [{
                "key": "benchmark", "kind": "work", "title": "Synthetic benchmark",
                "instruction": manifest["prompt"], "needs_workspace_write": False,
                **route, "options": {"billing": row.route.get("billing", "paid" if row.cost_tier == "prepaid" else "free")},
            }],
        }
    print_json(out)


def record(args, store):
    from src.memory.database import get_database_manager
    from src.memory.models import AgentRun

    live_config()
    with get_database_manager().get_sync_session() as session:
        attempt = session.get(AgentRun, UUID(args.attempt_id))
        if attempt is None:
            raise ValueError("Job attempt not found")
        store.record_attempt(args.run_id, attempt)
    item = store.get(args.run_id)
    print_json(bench.history_view(item["manifest"]["ledger_id"], run_id=args.run_id, store=store)["detail"])


def main():
    load_dotenv(ROOT / ".env")
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="action", required=True)
    prepare_parser = sub.add_parser("prepare", help="create a frozen prompt and manifest; no model call")
    prepare_parser.add_argument("--ledger-id", required=True)
    prepare_parser.add_argument("--use", choices=bench.supported_uses(), required=True)
    prepare_parser.add_argument("--revision", default=None, help="observed version/build label, if known")
    prepare_parser.add_argument("--anchor", action="store_true",
                                help="explicit calibration anchor with its existing score frozen")
    prepare_parser.add_argument("--max-tokens", type=int, default=12000)
    prepare_parser.add_argument("--allow-paid", action="store_true")
    prepare_parser.add_argument("--owner-agent-id", help="optional evaluation-only agent for proposed Job payload")
    record_parser = sub.add_parser("record", help="record an actual persisted Job attempt")
    record_parser.add_argument("--run-id", required=True)
    record_parser.add_argument("--attempt-id", required=True)
    imported = sub.add_parser("import", help="record an external transcript as unverified evidence")
    imported.add_argument("--run-id", required=True)
    imported.add_argument("--answer-file", type=Path, required=True)
    history = sub.add_parser("history")
    history.add_argument("--ledger-id", required=True)
    history.add_argument("--offset", type=int, default=0)
    detail = sub.add_parser("show")
    detail.add_argument("--run-id", required=True)
    sub.add_parser("suite", help="list public suite coverage without answer keys")
    args = p.parse_args()
    store = bench.BenchmarkStore()
    if args.action == "prepare":
        prepare(args, store)
    elif args.action == "record":
        record(args, store)
    elif args.action == "import":
        if args.answer_file.stat().st_size > bench.grading.MAX_OUTPUT * 4:
            raise ValueError("answer file too large")
        store.record_import(args.run_id, args.answer_file.read_text(encoding="utf-8-sig"))
        item = store.get(args.run_id)
        print_json(bench.history_view(item["manifest"]["ledger_id"], run_id=args.run_id, store=store)["detail"])
    elif args.action == "history":
        print_json(bench.history_view(args.ledger_id, offset=args.offset, store=store))
    elif args.action == "show":
        item = store.get(args.run_id)
        if item is None:
            raise ValueError("benchmark not found")
        print_json(bench.history_view(item["manifest"]["ledger_id"], run_id=args.run_id, store=store)["detail"])
    else:
        suite = bench.load_suite()
        print_json({
            "suite_id": suite["suite_id"], "version": suite["version"], "hash": bench.digest(suite),
            "description": suite["description"], "uses": bench.supported_uses(suite),
            "cases": [{"id": c["id"], "title": c["title"], "tier": c["tier"], "uses": c["uses"]} for c in suite["cases"]],
        })


if __name__ == "__main__":
    try:
        main()
    except (ValueError, LookupError, OSError, RuntimeError) as exc:
        raise SystemExit(str(exc)) from None

