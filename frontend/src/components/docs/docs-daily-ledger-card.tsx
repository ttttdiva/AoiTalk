"use client";

import { useEffect, useState } from "react";
import { ChevronDown, ChevronRight, Wallet } from "lucide-react";
import { withBasePath } from "@/lib/base-path";
import type { components } from "@/lib/api-types.gen";
import { formatYen } from "./supertag-views/aggregation";

type LedgerDailySummary = components["schemas"]["LedgerDailySummary"];

/**
 * Daily page reference strip: displays that day's household ledger entries
 * via live query without duplicating any transaction data into the Daily note.
 */
export function DailyLedgerCard({
  dayDate,
  onOpenNode,
}: {
  dayDate: string;
  onOpenNode: (nodeId: string) => void;
}) {
  const [data, setData] = useState<LedgerDailySummary | null>(null);
  const [expanded, setExpanded] = useState(false);

  useEffect(() => {
    const normalized = dayDate.slice(0, 10);
    if (!/^\d{4}-\d{2}-\d{2}$/.test(normalized)) return;
    const controller = new AbortController();
    fetch(withBasePath(`/api/python-proxy/api/docs/supertag-apps/ledger/daily/${encodeURIComponent(normalized)}`), {
      credentials: "include",
      cache: "no-store",
      signal: controller.signal,
    })
      .then((res) => (res.ok ? (res.json() as Promise<LedgerDailySummary>) : null))
      .then((payload) => {
        if (!controller.signal.aborted && payload) setData(payload);
      })
      .catch(() => {
        /* Silently omit reference strip if unavailable */
      });
    return () => controller.abort();
  }, [dayDate]);

  if (!data || data.count === 0) return null;

  return (
    <div className="mx-auto mb-4 w-full max-w-4xl rounded-xl border border-emerald-500/25 bg-emerald-500/5 px-3.5 py-2.5 text-xs">
      <button
        type="button"
        onClick={() => setExpanded((v) => !v)}
        className="flex w-full items-center justify-between gap-2 text-left"
        aria-expanded={expanded}
      >
        <div className="flex items-center gap-2 font-medium text-foreground">
          {expanded ? <ChevronDown className="size-3.5 text-muted-foreground" /> : <ChevronRight className="size-3.5 text-muted-foreground" />}
          <Wallet className="size-3.5 text-emerald-600 dark:text-emerald-400" />
          <span>この日の家計簿 ({data.count}件)</span>
        </div>
        <div className="flex items-center gap-3 tabular-nums">
          {data.expense > 0 ? <span className="font-semibold text-foreground">支出 {formatYen(data.expense)}</span> : null}
          {data.income > 0 ? <span className="font-semibold text-emerald-600 dark:text-emerald-400">収入 +{formatYen(data.income)}</span> : null}
        </div>
      </button>

      {expanded ? (
        <div className="mt-2.5 space-y-1.5 border-t border-emerald-500/15 pt-2">
          {data.entries.map((entry) => (
            <button
              key={entry.id}
              type="button"
              onClick={() => onOpenNode(entry.id)}
              className="flex w-full items-center justify-between gap-2 rounded-lg px-2 py-1 text-left transition-colors hover:bg-background/80"
            >
              <div className="flex min-w-0 items-center gap-2">
                <span className="rounded-full bg-background/80 px-1.5 py-0.5 text-[10px] text-muted-foreground">
                  {entry.category}
                </span>
                <span className="truncate font-medium text-foreground">{entry.title}</span>
                {entry.merchant ? <span className="truncate text-muted-foreground">・{entry.merchant}</span> : null}
              </div>
              <span className="shrink-0 font-semibold tabular-nums">
                {entry.kind === "収入" ? `+${formatYen(entry.amount)}` : formatYen(entry.amount)}
              </span>
            </button>
          ))}
        </div>
      ) : null}
    </div>
  );
}
