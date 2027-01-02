"use client";

import { useMemo, useState } from "react";
import { BarChart3, Calendar, Hash, Layers } from "lucide-react";
import type { DocsField, DocsFieldValue, DocsNode, DocsSupertag } from "../types";
import { fieldValueToDraft } from "../docs-utils";
import { nodeText } from "../docs-workspace-shared";
import {
  aggregateSupertagNodes,
  currentMonthJst,
  formatMonthLabel,
  shiftMonthStr,
} from "./aggregation";
import {
  CalendarHeatmap,
  CategoryBreakdownCard,
  ComparisonBarChart,
  MetricCard,
  RecordTimeline,
  ShareDonutChart,
} from "./widgets";

/**
 * Reusable Dashboard / Timeline renderer for ANY Supertag's saved view.
 * Automatically derives KPI cards, category breakdown, charts, calendar heatmap,
 * and timeline from the Supertag's typed fields (number / options / date).
 */
export function GenericSupertagDashboard({
  tag,
  nodes,
  fields,
  fieldValues,
  mode = "dashboard",
  onOpenNode,
}: {
  tag: DocsSupertag;
  nodes: DocsNode[];
  fields: DocsField[];
  fieldValues: DocsFieldValue[];
  mode?: "dashboard" | "timeline";
  onOpenNode: (nodeId: string) => void;
}) {
  const [month, setMonth] = useState(currentMonthJst);
  const [selectedDate, setSelectedDate] = useState<string | null>(null);
  const [categoryFilter, setCategoryFilter] = useState<string | null>(null);

  const accentColor =
    (typeof tag.config_json?.accent_color === "string" && tag.config_json.accent_color)
    || tag.color
    || "#10b981";

  const metrics = useMemo(
    () => aggregateSupertagNodes(nodes, fields, fieldValues, month, {
      numericFieldKey: typeof tag.config_json?.amount_field_key === "string"
        ? tag.config_json.amount_field_key : undefined,
      categoryFieldKey: typeof tag.config_json?.category_field_key === "string"
        ? tag.config_json.category_field_key : undefined,
      dateFieldKey: typeof tag.config_json?.date_field_key === "string"
        ? tag.config_json.date_field_key : undefined,
      aggregation: tag.config_json?.dashboard_aggregation === "average"
        ? "average" : "sum",
    }),
    [nodes, fields, fieldValues, month, tag.config_json],
  );

  const valueMap = useMemo(() => {
    const map = new Map<string, DocsFieldValue>();
    for (const fv of fieldValues) map.set(`${fv.node_id}:${fv.field_id}`, fv);
    return map;
  }, [fieldValues]);

  const filteredNodes = useMemo(() => {
    return nodes.filter((node) => {
      if (categoryFilter && metrics.categoryField) {
        const val = fieldValueToDraft(valueMap.get(`${node.id}:${metrics.categoryField.id}`)).trim() || "未分類";
        if (val !== categoryFilter) return false;
      }
      if (selectedDate) {
        const dFv = metrics.dateField ? valueMap.get(`${node.id}:${metrics.dateField.id}`) : undefined;
        const dStr = (dFv?.value_datetime ?? fieldValueToDraft(dFv) ?? node.day_date ?? node.created_at ?? "").slice(0, 10);
        if (dStr !== selectedDate) return false;
      }
      return true;
    });
  }, [nodes, categoryFilter, selectedDate, metrics.categoryField, metrics.dateField, valueMap]);

  const timelineGroups = useMemo(() => {
    const map = new Map<string, DocsNode[]>();
    for (const node of filteredNodes) {
      const dFv = metrics.dateField ? valueMap.get(`${node.id}:${metrics.dateField.id}`) : undefined;
      const dStr = (dFv?.value_datetime ?? fieldValueToDraft(dFv) ?? node.day_date ?? node.created_at ?? "").slice(0, 10) || "日付なし";
      const list = map.get(dStr) ?? [];
      list.push(node);
      map.set(dStr, list);
    }
    return Array.from(map.entries())
      .sort((a, b) => b[0].localeCompare(a[0]))
      .map(([date, items]) => ({ date, headerRight: `${items.length}件`, items }));
  }, [filteredNodes, metrics.dateField, valueMap]);

  if (mode === "timeline") {
    return (
      <div className="space-y-4">
        <RecordTimeline
          groups={timelineGroups}
          emptyLabel={`#${tag.name} の記録はまだありません`}
          renderItem={(node) => (
            <button
              type="button"
              onClick={() => onOpenNode(node.id)}
              className="flex w-full items-center justify-between gap-3 rounded-xl border border-border/70 bg-card/90 px-3.5 py-2.5 text-left transition-colors hover:bg-accent/50"
            >
              <div className="min-w-0">
                <div className="truncate text-sm font-medium text-foreground">{nodeText(node)}</div>
                {node.description ? (
                  <div className="truncate text-xs text-muted-foreground">{node.description}</div>
                ) : null}
              </div>
              {metrics.numericField ? (
                <span className="shrink-0 text-xs font-semibold tabular-nums text-foreground">
                  {fieldValueToDraft(valueMap.get(`${node.id}:${metrics.numericField.id}`)) || ""}
                </span>
              ) : null}
            </button>
          )}
        />
      </div>
    );
  }

  const formatNum = (v: number) => v.toLocaleString("ja-JP");

  return (
    <div className="space-y-5">
      <div className="grid gap-3 sm:grid-cols-3">
        <MetricCard
          label="総レコード数"
          value={`${metrics.totalCount.toLocaleString("ja-JP")} 件`}
          accentColor={accentColor}
          icon={<Hash className="size-4" />}
        />
        {metrics.numericField ? (
          <MetricCard
            label={`${metrics.numericField.name} 合計`}
            value={formatNum(metrics.numericSum)}
            subtext={`平均 ${formatNum(metrics.numericAvg)}`}
            accentColor={accentColor}
            icon={<BarChart3 className="size-4" />}
          />
        ) : (
          <MetricCard
            label="カテゴリ数"
            value={`${metrics.categories.length} 種類`}
            accentColor={accentColor}
            icon={<Layers className="size-4" />}
          />
        )}
        <MetricCard
          label="対象月"
          value={formatMonthLabel(month)}
          subtext={selectedDate ? `選択中: ${selectedDate}` : "カレンダーで日付絞込可"}
          accentColor={accentColor}
          icon={<Calendar className="size-4" />}
        />
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <CategoryBreakdownCard
          title={metrics.categoryField ? `${metrics.categoryField.name} 別集計` : "内訳"}
          items={metrics.categories}
          formatValue={formatNum}
          onSelectCategory={(cat) => setCategoryFilter((cur) => (cur === cat ? null : cat))}
        />
        <ShareDonutChart
          title="構成比"
          items={metrics.categories}
          centerLabel={metrics.numericField ? metrics.numericField.name : "合計"}
          centerValue={metrics.numericField ? formatNum(metrics.numericSum) : `${metrics.totalCount}件`}
          formatValue={formatNum}
        />
      </div>

      <div className="grid gap-4 lg:grid-cols-2">
        <ComparisonBarChart
          title="月別推移"
          data={metrics.monthlyPoints.map((p) => ({ label: p.month.slice(5) + "月", value: p.value }))}
          series={[{ key: "value", label: metrics.numericField?.name ?? "件数", color: accentColor }]}
          formatY={formatNum}
        />
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-muted-foreground">日別ヒートマップ ({formatMonthLabel(month)})</span>
            <div className="flex gap-1">
              <button
                type="button"
                className="rounded-lg border px-2 py-0.5 text-xs hover:bg-accent"
                onClick={() => { setMonth((m) => shiftMonthStr(m, -1)); setSelectedDate(null); }}
              >
                前月
              </button>
              <button
                type="button"
                className="rounded-lg border px-2 py-0.5 text-xs hover:bg-accent"
                onClick={() => { setMonth((m) => shiftMonthStr(m, 1)); setSelectedDate(null); }}
              >
                翌月
              </button>
            </div>
          </div>
          <CalendarHeatmap
            month={month}
            days={metrics.dailyPoints}
            selectedDate={selectedDate}
            onSelectDate={(d) => setSelectedDate((cur) => (cur === d ? null : d))}
            accentColor={accentColor}
            formatAmount={(v) => (v > 0 ? formatNum(v) : "")}
          />
        </div>
      </div>

      {(categoryFilter || selectedDate) ? (
        <div className="flex flex-wrap items-center gap-2 text-xs">
          <span className="text-muted-foreground">絞り込み中:</span>
          {categoryFilter ? (
            <button
              type="button"
              onClick={() => setCategoryFilter(null)}
              className="rounded-full bg-accent px-2.5 py-0.5 font-medium"
            >
              {categoryFilter} ×
            </button>
          ) : null}
          {selectedDate ? (
            <button
              type="button"
              onClick={() => setSelectedDate(null)}
              className="rounded-full bg-accent px-2.5 py-0.5 font-medium"
            >
              {selectedDate} ×
            </button>
          ) : null}
        </div>
      ) : null}

      <RecordTimeline
        groups={timelineGroups.slice(0, 10)}
        emptyLabel="一致するレコードがありません"
        renderItem={(node) => (
          <button
            type="button"
            onClick={() => onOpenNode(node.id)}
            className="flex w-full items-center justify-between gap-3 rounded-xl border border-border/70 bg-card/90 px-3.5 py-2 text-left text-xs transition-colors hover:bg-accent/50"
          >
            <span className="truncate font-medium text-foreground">{nodeText(node)}</span>
            {metrics.numericField ? (
              <span className="shrink-0 font-semibold tabular-nums">
                {fieldValueToDraft(valueMap.get(`${node.id}:${metrics.numericField.id}`))}
              </span>
            ) : null}
          </button>
        )}
      />
    </div>
  );
}
