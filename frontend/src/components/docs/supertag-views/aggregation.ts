import type { DocsField, DocsFieldValue, DocsNode } from "../types";
import { fieldValueToDraft } from "../docs-utils";

export type AccentPresetId = "emerald" | "sky" | "violet" | "rose" | "amber" | "slate";

export type AccentPreset = {
  id: AccentPresetId;
  label: string;
  hex: string;
  softBg: string;
  ring: string;
};

export const SUPERTAG_ACCENT_PRESETS: AccentPreset[] = [
  { id: "emerald", label: "エメラルド", hex: "#10b981", softBg: "rgba(16, 185, 129, 0.12)", ring: "rgba(16, 185, 129, 0.35)" },
  { id: "sky", label: "スカイ", hex: "#0ea5e9", softBg: "rgba(14, 165, 233, 0.12)", ring: "rgba(14, 165, 233, 0.35)" },
  { id: "violet", label: "バイオレット", hex: "#8b5cf6", softBg: "rgba(139, 92, 246, 0.12)", ring: "rgba(139, 92, 246, 0.35)" },
  { id: "rose", label: "ローズ", hex: "#f43f5e", softBg: "rgba(244, 63, 94, 0.12)", ring: "rgba(244, 63, 94, 0.35)" },
  { id: "amber", label: "アンバー", hex: "#f59e0b", softBg: "rgba(245, 158, 11, 0.12)", ring: "rgba(245, 158, 11, 0.35)" },
  { id: "slate", label: "スレート", hex: "#64748b", softBg: "rgba(100, 116, 139, 0.12)", ring: "rgba(100, 116, 139, 0.35)" },
];

export const CHART_PALETTE = [
  "#10b981",
  "#0ea5e9",
  "#f59e0b",
  "#f43f5e",
  "#8b5cf6",
  "#14b8a6",
  "#ec4899",
  "#6366f1",
  "#84cc16",
  "#f97316",
  "#06b6d4",
  "#64748b",
] as const;

export function formatYen(amount: number, opts?: { signed?: boolean }): string {
  const intAmount = Math.trunc(Math.round(amount));
  const absFormatted = Math.abs(intAmount).toLocaleString("ja-JP");
  if (opts?.signed) {
    if (intAmount > 0) return `+¥${absFormatted}`;
    if (intAmount < 0) return `-¥${absFormatted}`;
    return `¥0`;
  }
  return intAmount < 0 ? `-¥${absFormatted}` : `¥${absFormatted}`;
}

export function formatMonthLabel(month: string): string {
  const match = /^(\d{4})-(\d{2})$/.exec(month);
  if (!match) return month;
  return `${Number(match[1])}年${Number(match[2])}月`;
}

export function shiftMonthStr(month: string, delta: number): string {
  const match = /^(\d{4})-(\d{2})$/.exec(month);
  if (!match) return month;
  const total = Number(match[1]) * 12 + (Number(match[2]) - 1) + delta;
  const year = Math.floor(total / 12);
  const mon = ((total % 12) + 12) % 12;
  return `${String(year).padStart(4, "0")}-${String(mon + 1).padStart(2, "0")}`;
}

export function currentMonthJst(): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Tokyo",
    year: "numeric",
    month: "2-digit",
  }).formatToParts(new Date());
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return `${map.year}-${map.month}`;
}

export function todayDateJst(): string {
  const parts = new Intl.DateTimeFormat("en-CA", {
    timeZone: "Asia/Tokyo",
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).formatToParts(new Date());
  const map = Object.fromEntries(parts.map((p) => [p.type, p.value]));
  return `${map.year}-${map.month}-${map.day}`;
}

export type CategoryAggregate = {
  category: string;
  amount: number;
  count: number;
  sharePct: number;
  color: string;
  budget?: number | null;
  remaining?: number | null;
  utilizationPct?: number | null;
};

export type DailyAggregate = {
  date: string;
  expense: number;
  income: number;
  count: number;
  level: number;
};

export type GenericSupertagMetrics = {
  totalCount: number;
  numericField: DocsField | null;
  numericSum: number;
  numericAvg: number;
  categoryField: DocsField | null;
  categories: CategoryAggregate[];
  dateField: DocsField | null;
  dailyPoints: DailyAggregate[];
  monthlyPoints: Array<{ month: string; value: number; count: number }>;
};

function parseExactInteger(raw: DocsFieldValue | undefined): number | null {
  if (!raw) return null;
  if (typeof raw.value_number === "number" && Number.isFinite(raw.value_number)) {
    // Keep decimals (e.g. tok/s, seconds, GB); integer fields stay exact.
    return raw.value_number;
  }
  const text = fieldValueToDraft(raw).replace(/[,¥￥円\s]/g, "");
  if (/^-?\d+(\.\d+)?$/.test(text)) return Number.parseFloat(text);
  return null;
}

function extractIsoDate(node: DocsNode, fv: DocsFieldValue | undefined): string {
  if (fv?.value_datetime) return fv.value_datetime.slice(0, 10);
  const draft = fieldValueToDraft(fv).trim().slice(0, 10);
  if (/^\d{4}-\d{2}-\d{2}$/.test(draft)) return draft;
  if (node.day_date) return node.day_date.slice(0, 10);
  return (node.created_at ?? "").slice(0, 10);
}

/**
 * Reusable aggregation over any Supertag's nodes + typed fields.
 * Uses integer arithmetic for numeric totals to avoid floating-point drift.
 */
export type SupertagDashboardSelection = {
  /** system_key of the number field to chart (config_json.amount_field_key). */
  numericFieldKey?: string;
  /** system_key of the category field (config_json.category_field_key). */
  categoryFieldKey?: string;
  /** system_key of the date field (config_json.date_field_key). */
  dateFieldKey?: string;
  /** "average" for rates like tok/s where summing is meaningless. */
  aggregation?: "sum" | "average";
};

export function aggregateSupertagNodes(
  nodes: DocsNode[],
  fields: DocsField[],
  fieldValues: DocsFieldValue[],
  month?: string,
  selection?: SupertagDashboardSelection,
): GenericSupertagMetrics {
  const byKey = (key?: string) =>
    key ? fields.find((f) => f.system_key === key) ?? null : null;
  const numericField = byKey(selection?.numericFieldKey)
    ?? fields.find((f) => f.field_type === "number") ?? null;
  const categoryField = byKey(selection?.categoryFieldKey)
    ?? fields.find((f) => f.field_type === "options")
    ?? fields.find((f) => f.field_type === "text")
    ?? null;
  const dateField = byKey(selection?.dateFieldKey)
    ?? fields.find((f) => f.field_type === "date") ?? null;
  const averageMode = selection?.aggregation === "average";

  const valueMap = new Map<string, DocsFieldValue>();
  for (const fv of fieldValues) {
    valueMap.set(`${fv.node_id}:${fv.field_id}`, fv);
  }

  let numericSum = 0;
  let numericCount = 0;
  const catSums = new Map<string, { amount: number; count: number }>();
  const daySums = new Map<string, { value: number; count: number }>();
  const monthSums = new Map<string, { value: number; count: number }>();

  for (const node of nodes) {
    const numVal = numericField ? parseExactInteger(valueMap.get(`${node.id}:${numericField.id}`)) : null;
    const effectiveVal = numVal ?? 1;
    if (numVal !== null) {
      numericSum += numVal;
      numericCount += 1;
    }

    const catLabel = categoryField
      ? fieldValueToDraft(valueMap.get(`${node.id}:${categoryField.id}`)).trim() || "未分類"
      : "すべて";
    const curCat = catSums.get(catLabel) ?? { amount: 0, count: 0 };
    curCat.amount += effectiveVal;
    curCat.count += 1;
    catSums.set(catLabel, curCat);

    const isoDate = extractIsoDate(node, dateField ? valueMap.get(`${node.id}:${dateField.id}`) : undefined);
    if (/^\d{4}-\d{2}-\d{2}$/.test(isoDate)) {
      const curDay = daySums.get(isoDate) ?? { value: 0, count: 0 };
      curDay.value += effectiveVal;
      curDay.count += 1;
      daySums.set(isoDate, curDay);

      const m = isoDate.slice(0, 7);
      const curMonth = monthSums.get(m) ?? { value: 0, count: 0 };
      curMonth.value += effectiveVal;
      curMonth.count += 1;
      monthSums.set(m, curMonth);
    }
  }

  const totalWeight = Array.from(catSums.values()).reduce((acc, item) => acc + Math.max(0, item.amount), 0);
  const categories: CategoryAggregate[] = Array.from(catSums.entries())
    .map(([category, info]) => ({
      category,
      info: averageMode && info.count > 0
        ? { ...info, amount: Math.round((info.amount / info.count) * 100) / 100 }
        : info,
    }))
    .sort((a, b) => b.info.amount - a.info.amount || a.category.localeCompare(b.category, "ja"))
    .map(({ category, info }, index) => ({
      category,
      amount: info.amount,
      count: info.count,
      sharePct: totalWeight > 0 ? Math.round((Math.max(0, info.amount) * 1000) / totalWeight) / 10 : 0,
      color: CHART_PALETTE[index % CHART_PALETTE.length],
    }));

  const targetMonth = month || currentMonthJst();
  const [yStr, mStr] = targetMonth.split("-");
  const year = Number(yStr);
  const mon = Number(mStr);
  const daysInMonth = Number.isFinite(year) && Number.isFinite(mon) ? new Date(year, mon, 0).getDate() : 30;
  let maxDayVal = 0;
  for (let d = 1; d <= daysInMonth; d += 1) {
    const key = `${targetMonth}-${String(d).padStart(2, "0")}`;
    const v = daySums.get(key)?.value ?? 0;
    if (v > maxDayVal) maxDayVal = v;
  }
  const dailyPoints: DailyAggregate[] = [];
  for (let d = 1; d <= daysInMonth; d += 1) {
    const key = `${targetMonth}-${String(d).padStart(2, "0")}`;
    const info = daySums.get(key);
    const val = info?.value ?? 0;
    const ratio = maxDayVal > 0 ? val / maxDayVal : 0;
    const level = val <= 0 ? 0 : ratio <= 0.25 ? 1 : ratio <= 0.5 ? 2 : ratio <= 0.75 ? 3 : 4;
    dailyPoints.push({ date: key, expense: val, income: 0, count: info?.count ?? 0, level });
  }

  const monthlyPoints = Array.from(monthSums.entries())
    .sort((a, b) => a[0].localeCompare(b[0]))
    .slice(-6)
    .map(([m, info]) => ({
      month: m,
      value: averageMode && info.count > 0
        ? Math.round((info.value / info.count) * 100) / 100
        : info.value,
      count: info.count,
    }));

  return {
    totalCount: nodes.length,
    numericField,
    numericSum,
    numericAvg: numericCount > 0 ? Math.round((numericSum / numericCount) * 100) / 100 : 0,
    categoryField,
    categories,
    dateField,
    dailyPoints,
    monthlyPoints,
  };
}
