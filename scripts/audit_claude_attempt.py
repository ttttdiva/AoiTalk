"""Audit one terminal CLI attempt. Set AOITALK_AUDIT_DSN locally. Default is read-only."""
import argparse
import hashlib
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import UUID

FIELDS = ("input_tokens", "output_tokens", "cached_input_tokens")


def verified_usage(data, session, model, start, end, old):
    messages = {}
    for line in data.splitlines():
        event = json.loads(line)
        if event.get("type") != "assistant":
            continue
        message = event["message"]
        usage = message["usage"]
        stamp = datetime.fromisoformat(event["timestamp"]).astimezone(timezone.utc).replace(tzinfo=None)
        if (not start <= stamp <= end or event.get("sessionId") != session or event.get("isSidechain")
                or not message.get("id") or message.get("model") not in (model, "<synthetic>")):
            raise ValueError("ambiguous session, model or interval")
        values = [usage[k] for k in ("input_tokens", "cache_creation_input_tokens",
                                     "cache_read_input_tokens", "output_tokens")]
        if any(type(v) is not int or v < 0 for v in values):
            raise ValueError("invalid usage")
        if message["model"] == "<synthetic>" and any(values):
            raise ValueError("unexpected synthetic usage")
        messages[message["id"]] = (sum(values[:3]), values[3], values[2])
    suffix = [0, 0, 0]
    found = False
    for row in reversed(list(messages.values())):
        suffix = [a + b for a, b in zip(suffix, row)]
        found |= suffix == [old[k] for k in FIELDS]
    if not found:
        raise ValueError("recorded usage is not an exact suffix")
    return {**old, **dict(zip(FIELDS, suffix))}


def audit(conn, run_id, source, mode="dry-run"):
    from psycopg.types.json import Jsonb

    lock = "" if mode == "dry-run" else " FOR UPDATE"
    job, status, start, end, handle, result, meta = conn.execute(
        "SELECT job_id,status,started_at,ended_at,resume_handle_json,result,run_metadata "
        "FROM agent_runs WHERE id=%s AND executor_id='claude_code'" + lock, (run_id,)
    ).fetchone()
    state, aggregate = conn.execute("SELECT status,usage_json FROM agent_jobs WHERE id=%s" + lock,
                                    (job,)).fetchone()
    terminal = {"cancelled", "succeeded", "failed"}
    if status not in terminal or state not in terminal:
        raise ValueError("only terminal attempts and jobs")
    session = handle["native_session_id"]
    if source.stem != session or conn.execute(
        "SELECT count(*) FROM agent_runs WHERE resume_handle_json->>'native_session_id'=%s", (session,)
    ).fetchone()[0] != 1:
        raise ValueError("shared or mismatched session")
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    old = result["usage"]
    history = meta.get("usage_audit", [])
    if mode == "restore":
        last = history[-1]
        if last["mode"] != "apply" or last["after"] != old or last["sha256"] != digest:
            raise ValueError("audit precondition changed")
        new = last["before"]
    else:
        new = verified_usage(data, session, old["model"], start, end, old)
    delta = {k: new[k] - old[k] for k in FIELDS}
    if lock and any(delta.values()):
        totals = dict.fromkeys(FIELDS, 0)
        for result_row, progress in conn.execute(
                "SELECT result,progress_json FROM agent_runs WHERE job_id=%s", (job,)):
            usage = (result_row or {}).get("usage") or (progress or {}).get("usage") or {}
            for k in FIELDS:
                totals[k] += usage.get(k) or 0
        if any(totals[k] != aggregate[k] for k in FIELDS):
            raise ValueError("job aggregate already diverged")
        receipt = dict(mode=mode, sha256=digest, before=old, after=new,
                       at=datetime.now(timezone.utc).isoformat())
        conn.execute("UPDATE agent_runs SET result=%s,run_metadata=%s WHERE id=%s",
                     (Jsonb({**result, "usage": new}), Jsonb({**meta, "usage_audit": [*history, receipt]}), run_id))
        conn.execute("UPDATE agent_jobs SET usage_json=%s WHERE id=%s",
                     (Jsonb({**aggregate, **{k: aggregate[k] + delta[k] for k in FIELDS}}), job))
    return delta


if __name__ == "__main__":
    import psycopg

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run", type=UUID)
    parser.add_argument("transcript", type=Path)
    parser.add_argument("--mode", choices=("dry-run", "apply", "restore"), default="dry-run")
    args = parser.parse_args()
    with psycopg.connect(os.environ["AOITALK_AUDIT_DSN"]) as db:
        db.read_only = args.mode == "dry-run"
        print(audit(db, args.run, args.transcript, args.mode))
