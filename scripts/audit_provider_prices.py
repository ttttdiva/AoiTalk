"""全期間を読取専用で検算する。モデル名は公開カタログに一致したものだけを表示する。"""
from __future__ import annotations

import logging
import sys
from collections import Counter, defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import text

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.pricing.engine import PricingEngine, UsageInput
from src.services.pricing.providers import canonical_provider, is_cli_provider, is_local_provider

QUERY = """
SELECT provider, model, requested_model, resolved_model, created_at, input_tokens, output_tokens,
       cache_read_tokens, cached_tokens, cache_write_tokens, reasoning_tokens, total_tokens,
       provider_reported_cost, tool_invocations, list_total_cost, pricing_status,
       provider_reported_cost_details ->> 'cache_write_ttl' AS ttl,
       pricing_reconciliation IS NOT NULL AS reconciled
FROM token_usage
"""


def classify(row, engine):
    provider = canonical_provider(row.provider)
    if row.provider_reported_cost is not None:
        return "reported", None
    if is_local_provider(provider) or is_cli_provider(provider):
        return "local_or_subscription", None
    if row.created_at is None:
        return "missing_date", None
    name = row.requested_model or row.model
    rule = engine.resolve(provider, name, row.resolved_model, at=row.created_at)
    if rule is None:
        return "unverified", None
    # A published calendar day alone does not establish a UTC switch instant.
    if provider == "openai":
        boundaries = {
            "gpt-5.6-sol": (date(2026, 8, 21), date(2026, 11, 30)),
            "gpt-5.6-terra": (date(2026, 7, 30),),
            "gpt-5.6-luna": (date(2026, 7, 30),),
        }
        if any(abs((row.created_at.date() - d).days) <= 1 for d in boundaries.get(rule.canonical_model, ())):
            return "transition", None
    if row.cache_write_tokens and not row.ttl:
        return "missing_write_ttl", None
    if row.cache_read_tokens is not None and row.cached_tokens not in (None, 0, row.cache_read_tokens):
        return "cache_conflict", None
    usage = UsageInput(
        provider=provider, requested_model=name, resolved_model=row.resolved_model,
        occurred_at=row.created_at, input_tokens=row.input_tokens, output_tokens=row.output_tokens,
        cached_tokens=row.cache_read_tokens or row.cached_tokens or 0,
        cache_write_tokens=row.cache_write_tokens or 0, reasoning_tokens=row.reasoning_tokens or 0,
        reported_total_tokens=row.total_tokens, tool_invocations=row.tool_invocations,
        provider_reported_cost_details={"cache_write_ttl": row.ttl} if row.ttl else None,
    )
    result = engine.calculate(usage)
    if result.is_unknown:
        return ("partial", result.list_total_cost) if result.list_total_cost else ("unverified", None)
    return "standard_list", result.list_total_cost


def main():
    logging.disable(logging.CRITICAL)
    from src.memory.database import DatabaseManager

    engine = PricingEngine.from_catalog_file()
    totals = defaultdict(Counter)
    names = defaultdict(set)
    counts = Counter()
    public = {rule.provider for rule in engine._rules} | {"kilo", "nvidia-nim", "zai"}
    with DatabaseManager(existing_only=True).sync_engine.connect() as conn:
        conn.exec_driver_sql("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
        for row in conn.execution_options(yield_per=1000).execute(text(QUERY)):
            provider = canonical_provider(row.provider)
            label = provider if provider in public else "other"
            names[label].update(n for n in (row.model, row.requested_model, row.resolved_model) if n)
            status, cost = classify(row, engine)
            counts[status] += 1
            rule = engine.resolve(provider, row.requested_model or row.model, row.resolved_model,
                                  at=row.created_at) if row.created_at else None
            model = rule.canonical_model if rule else "-"
            bucket = totals[label, model, status]
            bucket["n"] += 1
            bucket["preserved"] += int(row.reconciled)
            bucket["stored"] += row.list_total_cost or Decimal(0)
            if cost is not None:
                bucket["estimated"] += cost
                bucket["different"] += int(row.list_total_cost != cost)
    print("rows", sum(counts.values()), dict(counts))
    print("distinct labels", {key: len(value) for key, value in sorted(names.items())})
    print("provider model class n preserved stored_USD recalculated_USD changed")
    for key, values in sorted(totals.items()):
        print(*key, values["n"], values["preserved"], values["stored"],
              values.get("estimated", "unverified"), values["different"])


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        sys.exit(type(exc).__name__)
