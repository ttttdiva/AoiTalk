"""保存済み単価だけで内訳差のあるゼロ行を補正する。既定は読取のみ。"""
import argparse
import hashlib
import logging
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

FIELDS = ("list_input_cost", "list_output_cost", "list_total_cost",
          "input_cost", "output_cost", "total_cost")
VERSION = "partial-token-cost-v1"
QUERY = """
SELECT id, input_tokens, cached_tokens, output_tokens, applied_input_rate,
       applied_cached_input_rate, applied_output_rate
FROM token_usage
WHERE pricing_status='unknown' AND pricing_rule_id IS NOT NULL
AND total_tokens > input_tokens + output_tokens
AND input_tokens >= cached_tokens AND cached_tokens >= 0 AND output_tokens >= 0
AND cache_read_tokens = cached_tokens AND cache_write_tokens = 0 AND reasoning_tokens = 0
AND applied_input_rate > 0 AND applied_cached_input_rate >= 0 AND applied_output_rate > 0
AND provider_reported_cost IS NULL AND pricing_reconciliation IS NULL
AND coalesce(tool_invocations::text,'null') IN ('null','{}')
AND list_input_cost=0 AND list_output_cost=0 AND list_tool_cost=0 AND list_total_cost=0
AND input_cost=0 AND output_cost=0 AND total_cost=0 ORDER BY id
"""


def amounts(row):
    def cost(value):
        if not value.is_finite():
            raise ValueError("nonfinite price")
        return (value / 1_000_000).quantize(Decimal("1e-10"), rounding=ROUND_HALF_UP)

    inp = cost((row.input_tokens - row.cached_tokens) * row.applied_input_rate
               + row.cached_tokens * row.applied_cached_input_rate)
    out = cost(row.output_tokens * row.applied_output_rate)
    return inp, out, inp + out


STATUS_QUERY = """
SELECT id, list_total_cost, total_tokens, input_tokens, output_tokens, reasoning_tokens
FROM token_usage
WHERE provider='gemini' AND pricing_status='priced' AND list_total_cost>0
AND total_tokens > input_tokens + output_tokens + reasoning_tokens
AND provider_reported_cost IS NULL AND pricing_reconciliation IS NULL ORDER BY id
"""


def run(connection, apply_digest=None):
    import json

    rows = connection.execute(text(QUERY + (" FOR UPDATE" if apply_digest else "")))
    changes = []
    digest = hashlib.sha256()
    for row in rows:
        values = amounts(row)
        if values[-1] <= 0:
            continue
        digest.update(repr(tuple(row)).encode())
        changes.append(dict(zip(FIELDS, values * 2), row_id=row.id))
    incomplete = list(connection.execute(text(STATUS_QUERY + (" FOR UPDATE" if apply_digest else ""))))
    for row in incomplete:
        digest.update(repr(tuple(row)).encode())
    print("status_only", len(incomplete), "existing_usd", sum(r.list_total_cost for r in incomplete))
    total = sum((item["list_total_cost"] for item in changes), Decimal(0))
    print("eligible", len(changes), "estimate_usd", total, "digest", digest.hexdigest())
    if apply_digest:
        if apply_digest != digest.hexdigest():
            raise ValueError("dry run mismatch")
        # All six original fields are exactly zero, reconciliation was SQL NULL.
        # Do not modify the unknown status, usage, settlements or balances.
        for item in changes:
            item["receipt"] = json.dumps({"version": VERSION, "before": dict.fromkeys(FIELDS, 0),
                                          "after": {k: str(item[k]) for k in FIELDS}})
        if incomplete:
            receipt = json.dumps({"version": VERSION + "-status", "before": {"pricing_status": "priced"},
                                  "after": {"pricing_status": "unknown"}})
            connection.execute(text("UPDATE token_usage SET pricing_status='unknown', "
                                    "pricing_reconciliation=CAST(:receipt AS json) WHERE id=:row_id"),
                               [{"row_id": row.id, "receipt": receipt} for row in incomplete])
            if connection.execute(text(STATUS_QUERY)).first():
                raise ValueError("status verification failed")
        if changes:
            assignments = ", ".join(f"{key}=:{key}" for key in FIELDS)
            connection.execute(text(f"UPDATE token_usage SET {assignments}, "
                                    "pricing_reconciliation=CAST(:receipt AS json) WHERE id=:row_id"), changes)
            if connection.execute(text(QUERY)).first():
                raise ValueError("verification failed")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply-digest")
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    from src.memory.database import DatabaseManager

    engine = DatabaseManager(existing_only=True).sync_engine
    with engine.begin() as connection:
        if not args.apply_digest:
            connection.exec_driver_sql("SET TRANSACTION READ ONLY")
        run(connection, args.apply_digest)
    print("committed" if args.apply_digest else "dry-run")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        sys.exit(type(error).__name__)
