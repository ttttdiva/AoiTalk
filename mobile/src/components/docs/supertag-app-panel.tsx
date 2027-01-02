import React, { useEffect, useMemo, useRef, useState } from "react";
import { Pressable, ScrollView, StyleSheet, View } from "react-native";
import { ActivityIndicator, Text } from "react-native-paper";
import { docsRepo } from "../../repositories/docs";
import type { DocsField, DocsFieldValue, DocsNode, DocsSupertag } from "../../types/api";
import { workspacePalette } from "../workspace-palette";

/**
 * Supertagアプリ埋め込み（モバイル）: ページ本文の最上部に、配下レコードの
 * 表とグラフを主画面として出す。Web版 supertag-app-panel と同じ設計で、
 * タグ・レコードをタブの奥に隠さない。データは端末内DBから読む。
 */
export function resolveMobileSupertagApp(
  displayProps: Record<string, unknown> | null | undefined,
  tags: DocsSupertag[],
  descendantTags: DocsSupertag[],
): DocsSupertag | null {
  const configured = typeof displayProps?.supertag_app === "string" ? displayProps.supertag_app : "";
  if (configured) return tags.find((tag) => tag.system_key === configured) ?? null;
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

export type MobileAppRow = {
  node: DocsNode;
  fields: Array<{ field: DocsField; value: DocsFieldValue | null }>;
};

export function aggregateMobileAppChart(
  rows: MobileAppRow[],
  categoryKey: string | undefined,
  amountKey: string | undefined,
  aggregation: string | undefined,
): Array<{ label: string; value: number; count: number }> {
  if (!categoryKey || !amountKey) return [];
  const groups = new Map<string, { sum: number; count: number }>();
  for (const row of rows) {
    const label = row.fields.find(({ field }) => field.system_key === categoryKey)?.value?.value_text?.trim()
      || row.node.title;
    const amount = row.fields.find(({ field }) => field.system_key === amountKey)?.value?.value_number;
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

function valueText(value: DocsFieldValue | null): string {
  if (!value) return "—";
  if (typeof value.value_number === "number") {
    return value.value_number.toLocaleString("ja-JP", { maximumFractionDigits: 3 });
  }
  return value.value_text ?? value.value_datetime?.slice(0, 10) ?? "—";
}

export function SupertagAppPanel({
  node,
  reloadToken,
  onOpen,
  onHiddenNodeIds,
}: {
  node: DocsNode;
  reloadToken: number;
  onOpen: (nodeId: string) => void;
  onHiddenNodeIds?: (ids: string[]) => void;
}) {
  const [state, setState] = useState<{
    tag: DocsSupertag;
    rows: MobileAppRow[];
    columns: DocsField[];
  } | null>(null);
  const [loading, setLoading] = useState(true);
  const hiddenRef = useRef(onHiddenNodeIds);
  hiddenRef.current = onHiddenNodeIds;

  useEffect(() => {
    let active = true;
    setLoading(true);
    void (async () => {
      try {
        const descendants: DocsNode[] = [];
        let frontier = await docsRepo.listChildren(node.id);
        for (let depth = 0; depth < 3 && frontier.length > 0; depth += 1) {
          descendants.push(...frontier);
          const next = await Promise.all(frontier.map((child) => docsRepo.listChildren(child.id)));
          frontier = next.flat();
        }
        const [allTags, descendantTags] = await Promise.all([
          docsRepo.listSupertags(),
          Promise.all(descendants.map((child) => docsRepo.getNodeTags(child.id))),
        ]);
        const tag = resolveMobileSupertagApp(
          node.display_props,
          allTags,
          descendantTags.flat(),
        );
        if (!active) return;
        if (!tag) {
          setState(null);
          hiddenRef.current?.([]);
          return;
        }
        const recordNodes = descendants.filter((child, index) =>
          descendantTags[index]?.some((item) => item.id === tag.id));
        const sectionIds = descendants
          .filter((child) => !recordNodes.some((record) => record.id === child.id))
          .filter((child) => {
            const kids = descendants.filter((kid) => kid.parent_id === child.id);
            return kids.length > 0 && kids.every((kid) => recordNodes.some((record) => record.id === kid.id));
          })
          .map((child) => child.id);
        hiddenRef.current?.([...recordNodes.map((record) => record.id), ...sectionIds]);
        const rows = await Promise.all(recordNodes.map(async (record) => ({
          node: record,
          fields: await docsRepo.getQueryNodeFieldValues(record.id),
        })));
        if (!active) return;
        const tagFields = (await docsRepo.getClipSupertagFields([tag.id]))[tag.id] ?? [];
        if (!active) return;
        const pinned = tag.pinned_field_ids ?? [];
        const columns = [...tagFields].sort((a, b) => {
          const pa = pinned.indexOf(a.id);
          const pb = pinned.indexOf(b.id);
          if (pa !== -1 || pb !== -1) return (pa === -1 ? 999 : pa) - (pb === -1 ? 999 : pb);
          return (a.sort_order ?? 0) - (b.sort_order ?? 0);
        });
        setState({ tag, rows, columns });
      } catch {
        if (active) setState(null);
      } finally {
        if (active) setLoading(false);
      }
    })();
    return () => {
      active = false;
    };
  }, [node.id, node.display_props, reloadToken]);

  const chart = useMemo(() => {
    if (!state) return [];
    const config = state.tag.config_json ?? {};
    return aggregateMobileAppChart(
      state.rows,
      typeof config.category_field_key === "string" ? config.category_field_key : undefined,
      typeof config.amount_field_key === "string" ? config.amount_field_key : undefined,
      typeof config.dashboard_aggregation === "string" ? config.dashboard_aggregation : undefined,
    );
  }, [state]);

  if (loading && !state) {
    return (
      <View style={styles.loading} testID="docs-supertag-app-loading">
        <ActivityIndicator size="small" color="#c084fc" />
      </View>
    );
  }
  if (!state) return null;

  const config = state.tag.config_json ?? {};
  const amountKey = typeof config.amount_field_key === "string" ? config.amount_field_key : undefined;
  const amountField = state.columns.find((field) => field.system_key === amountKey);
  const accent = (typeof config.accent_color === "string" && config.accent_color) || state.tag.color || "#8b5cf6";
  const chartMax = chart.reduce((max, item) => Math.max(max, item.value), 0);
  const sortedRows = [...state.rows].sort((a, b) => {
    const av = a.fields.find(({ field }) => field.system_key === amountKey)?.value?.value_number ?? -Infinity;
    const bv = b.fields.find(({ field }) => field.system_key === amountKey)?.value?.value_number ?? -Infinity;
    return bv - av;
  });

  return (
    <View style={styles.panel} testID="docs-supertag-app-panel">
      <Text style={styles.title}>
        {state.tag.name}
        <Text style={styles.count}>  {state.rows.length}件</Text>
      </Text>
      {chart.length > 0 && amountField ? (
        <View style={styles.chart}>
          <Text style={styles.chartLabel}>
            {amountField.name}{config.dashboard_aggregation === "average" ? "（モデル別平均）" : ""}
          </Text>
          {chart.map((item) => (
            <View key={item.label} style={styles.chartRow}>
              <Text style={styles.chartName} numberOfLines={1}>{item.label}</Text>
              <View style={styles.barTrack}>
                <View
                  style={[
                    styles.bar,
                    {
                      width: `${chartMax > 0 ? Math.max(1, (item.value / chartMax) * 100) : 0}%`,
                      backgroundColor: accent,
                    },
                  ]}
                />
              </View>
              <Text style={styles.chartValue}>
                {item.value.toLocaleString("ja-JP", { maximumFractionDigits: 1 })}
                {item.count > 1 ? ` (${item.count}件)` : ""}
              </Text>
            </View>
          ))}
        </View>
      ) : null}
      <ScrollView horizontal showsHorizontalScrollIndicator={false}>
        <View>
          <View style={[styles.tableRow, styles.tableHeader]}>
            <Text style={[styles.cell, styles.recordCell, styles.headerCell]}>レコード</Text>
            {state.columns.map((field) => (
              <Text key={field.id} style={[styles.cell, styles.headerCell]} numberOfLines={1}>{field.name}</Text>
            ))}
          </View>
          {sortedRows.map((row) => (
            <View key={row.node.id} style={styles.tableRow}>
              <Pressable
                style={[styles.cell, styles.recordCell]}
                accessibilityRole="button"
                accessibilityLabel={`${row.node.title}を開く`}
                onPress={() => onOpen(row.node.id)}
              >
                <Text style={styles.recordTitle} numberOfLines={2}>{row.node.title}</Text>
              </Pressable>
              {state.columns.map((field) => (
                <Text key={field.id} style={styles.cell} numberOfLines={2}>
                  {valueText(row.fields.find((entry) => entry.field.id === field.id)?.value ?? null)}
                </Text>
              ))}
            </View>
          ))}
        </View>
      </ScrollView>
    </View>
  );
}

const styles = StyleSheet.create({
  loading: { paddingVertical: 16, alignItems: "center" },
  panel: {
    marginHorizontal: 8,
    marginBottom: 12,
    padding: 12,
    borderRadius: 12,
    borderWidth: StyleSheet.hairlineWidth,
    borderColor: workspacePalette.border,
    backgroundColor: workspacePalette.surface,
  },
  title: { color: workspacePalette.text, fontSize: 15, fontWeight: "700", marginBottom: 10 },
  count: { color: workspacePalette.muted, fontSize: 12, fontWeight: "400" },
  chart: { gap: 5, marginBottom: 14 },
  chartLabel: { color: workspacePalette.muted, fontSize: 12, marginBottom: 2 },
  chartRow: { flexDirection: "row", alignItems: "center", gap: 8 },
  chartName: { width: 118, color: workspacePalette.muted, fontSize: 11, textAlign: "right" },
  barTrack: { flex: 1, height: 14, borderRadius: 4, backgroundColor: workspacePalette.raised, overflow: "hidden" },
  bar: { height: "100%", borderRadius: 4 },
  chartValue: { width: 76, color: workspacePalette.text, fontSize: 11 },
  tableRow: { flexDirection: "row", borderBottomWidth: StyleSheet.hairlineWidth, borderBottomColor: workspacePalette.raised },
  tableHeader: { borderBottomColor: workspacePalette.border },
  cell: { width: 104, paddingHorizontal: 6, paddingVertical: 7, color: workspacePalette.text, fontSize: 12 },
  recordCell: { width: 150 },
  headerCell: { color: workspacePalette.muted, fontWeight: "600" },
  recordTitle: { color: workspacePalette.text, fontSize: 12, fontWeight: "600" },
});
