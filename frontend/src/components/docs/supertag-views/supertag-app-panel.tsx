"use client";

import { useEffect, useMemo, useState } from "react";
import { Gauge } from "lucide-react";
import type { DocsField, DocsFieldValue, DocsNode, DocsSupertag } from "../types";
import { fieldValueToDraft } from "../docs-utils";
import { nodeText, type DocsApiFetch, type DocsQueryResponse } from "../docs-workspace-shared";

/**
 * Supertagアプリ埋め込み: ページ本文の最上部に、そのページが扱う
 * レコードSupertagの表とグラフを主画面として出す。
 * Supertagが違えばタスク管理にもカレンダーにもなる、という設計の
 * 「ページ自体がアプリになる」形。タブの奥に隠さない。
 *
 * 対象の決め方:
 * 1. ページの display_props.supertag_app（system_key）があればそれ
 * 2. 無ければ、配下のレコードに付いた「集計設定を持つレコードSupertag」
 *    （config_json に amount_field_key と category_field_key があるもの）
 */
export function supertagAppForPage({
  displayProps,
  tags,
  descendantTags,
}: {
  displayProps: Record<string, unknown> | null | undefined;
  tags: DocsSupertag[];
  descendantTags: DocsSupertag[];
}): DocsSupertag | null {
  const configured = typeof displayProps?.supertag_app === "string" ? displayProps.supertag_app : "";
  if (configured) {
    return tags.find((tag) => tag.system_key === configured) ?? null;
  }
  const seen = new Set<string>();
  for (const tag of descendantTags) {
    if (seen.has(tag.id)) continue;
    seen.add(tag.id);
    const config = tag.config_json ?? {};
    if (
      typeof config.amount_field_key === "string"
      && typeof config.category_field_key === "string"
      && config.default_layout === "dashboard"
    ) {
      return tag;
    }
  }
  return null;
}

export type SupertagAppRow = {
  node: DocsNode;
  values: Map<string, DocsFieldValue>;
};

/** カテゴリ別の平均（dashboard_aggregation=average）または合計。降順。 */
export function aggregateAppChart(
  rows: SupertagAppRow[],
  categoryField: DocsField | undefined,
  amountField: DocsField | undefined,
  aggregation: string | undefined,
): Array<{ label: string; value: number; count: number }> {
  if (!categoryField || !amountField) return [];
  const groups = new Map<string, { sum: number; count: number }>();
  for (const row of rows) {
    const label = fieldValueToDraft(row.values.get(categoryField.id)).trim() || nodeText(row.node);
    const amount = row.values.get(amountField.id)?.value_number;
    if (typeof amount !== "number" || !Number.isFinite(amount)) continue;
    const group = groups.get(label) ?? { sum: 0, count: 0 };
    group.sum += amount;
    group.count += 1;
    groups.set(label, group);
  }
  return Array.from(groups.entries())
    .map(([label, group]) => ({
      label,
      value: aggregation === "average" ? group.sum / group.count : group.sum,
      count: group.count,
    }))
    .sort((a, b) => b.value - a.value);
}

function formatNumber(value: number): string {
  return value.toLocaleString("ja-JP", { maximumFractionDigits: 3 });
}

export function SupertagAppPanel({
  apiFetch,
  tag,
  fields,
  onOpenNode,
}: {
  apiFetch: DocsApiFetch;
  tag: DocsSupertag;
  fields: DocsField[];
  onOpenNode: (nodeId: string) => void;
}) {
  const [rows, setRows] = useState<SupertagAppRow[] | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let active = true;
    setRows(null);
    setError("");
    apiFetch<DocsQueryResponse>("/api/docs/query", {
      method: "POST",
      body: JSON.stringify({ query_json: { and: [{ tag: tag.id }] }, limit: 200 }),
    })
      .then((data) => {
        if (!active) return;
        const valuesByNode = new Map<string, Map<string, DocsFieldValue>>();
        for (const value of data.field_values ?? []) {
          const map = valuesByNode.get(value.node_id) ?? new Map();
          map.set(value.field_id, value);
          valuesByNode.set(value.node_id, map);
        }
        setRows(
          (data.nodes ?? [])
            .filter((node) => !node.archived_at)
            .map((node) => ({ node, values: valuesByNode.get(node.id) ?? new Map() })),
        );
      })
      .catch((cause: unknown) => {
        if (active) setError(cause instanceof Error ? cause.message : "レコードを取得できませんでした");
      });
    return () => {
      active = false;
    };
  }, [apiFetch, tag.id]);

  const config = tag.config_json ?? {};
  const amountField = fields.find((field) => field.system_key === config.amount_field_key);
  const categoryField = fields.find((field) => field.system_key === config.category_field_key);
  const columns = useMemo(() => {
    const pinned = tag.pinned_field_ids ?? [];
    return [...fields].sort((a, b) => {
      const pa = pinned.indexOf(a.id);
      const pb = pinned.indexOf(b.id);
      if (pa !== -1 || pb !== -1) return (pa === -1 ? 999 : pa) - (pb === -1 ? 999 : pb);
      return a.sort_order - b.sort_order;
    });
  }, [fields, tag.pinned_field_ids]);
  const sortedRows = useMemo(() => {
    if (!rows || !amountField) return rows ?? [];
    return [...rows].sort(
      (a, b) =>
        (b.values.get(amountField.id)?.value_number ?? -Infinity)
        - (a.values.get(amountField.id)?.value_number ?? -Infinity),
    );
  }, [rows, amountField]);
  const chart = useMemo(
    () => aggregateAppChart(rows ?? [], categoryField, amountField, config.dashboard_aggregation as string | undefined),
    [rows, categoryField, amountField, config.dashboard_aggregation],
  );
  const chartMax = chart.reduce((max, item) => Math.max(max, item.value), 0);
  const accent = (typeof config.accent_color === "string" && config.accent_color) || tag.color || "#8b5cf6";

  return (
    <section
      data-testid="docs-supertag-app-panel"
      aria-label={`${tag.name}アプリ`}
      className="mb-6 rounded-xl border border-border bg-card p-4"
    >
      <div className="mb-3 flex items-center gap-2">
        <Gauge className="size-4" style={{ color: accent }} aria-hidden="true" />
        <h2 className="text-sm font-semibold text-foreground">{tag.name}</h2>
        <span className="text-xs text-muted-foreground">
          {rows === null ? "読み込み中…" : `${rows.length}件`}
        </span>
      </div>
      {error ? <p className="text-sm text-destructive">{error}</p> : null}
      {rows !== null && rows.length === 0 && !error ? (
        <p className="text-sm text-muted-foreground">レコードはまだありません</p>
      ) : null}
      {chart.length > 0 && amountField ? (
        <div className="mb-5 space-y-1.5" aria-label={`${amountField.name}の比較グラフ`}>
          <div className="text-xs font-medium text-muted-foreground">
            {amountField.name}
            {config.dashboard_aggregation === "average" ? "（モデル別平均）" : "（合計）"}
          </div>
          {chart.map((item) => (
            <div key={item.label} className="flex items-center gap-2 text-xs">
              <span className="w-44 shrink-0 truncate text-right text-muted-foreground" title={item.label}>
                {item.label}
              </span>
              <span className="h-4 min-w-0 flex-1 overflow-hidden rounded bg-muted/40">
                <span
                  className="block h-full rounded"
                  style={{ width: `${chartMax > 0 ? Math.max(1, (item.value / chartMax) * 100) : 0}%`, backgroundColor: accent }}
                />
              </span>
              <span className="w-20 shrink-0 tabular-nums text-foreground">
                {formatNumber(item.value)}
                {item.count > 1 ? <span className="text-muted-foreground"> ({item.count}件)</span> : null}
              </span>
            </div>
          ))}
        </div>
      ) : null}
      {sortedRows.length > 0 ? (
        <div className="overflow-x-auto">
          <table className="w-full min-w-max border-collapse text-xs">
            <thead>
              <tr className="border-b border-border text-left text-muted-foreground">
                <th className="px-2 py-1.5 font-medium">レコード</th>
                {columns.map((field) => (
                  <th key={field.id} className="px-2 py-1.5 font-medium">{field.name}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {sortedRows.map(({ node, values }) => (
                <tr key={node.id} className="border-b border-border/60 last:border-b-0 hover:bg-accent/30">
                  <td className="max-w-64 px-2 py-1.5">
                    <button
                      type="button"
                      className="block max-w-full truncate text-left font-medium text-foreground hover:underline"
                      title={nodeText(node)}
                      onClick={() => onOpenNode(node.id)}
                    >
                      {nodeText(node)}
                    </button>
                  </td>
                  {columns.map((field) => {
                    const value = values.get(field.id);
                    const draft = fieldValueToDraft(value);
                    return (
                      <td key={field.id} className="max-w-56 truncate px-2 py-1.5 tabular-nums text-foreground" title={draft}>
                        {typeof value?.value_number === "number" ? formatNumber(value.value_number) : draft || "—"}
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : null}
    </section>
  );
}
