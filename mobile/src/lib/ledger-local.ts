/**
 * Offline-first Household Ledger (家計簿) store backed exclusively by AoiTalk Docs SQLite
 * (`docsRepo`) and existing bidirectional sync outbox.
 *
 * All monetary amounts are strictly integer JPY (no floating-point accumulation).
 */

import { docsRepo } from "../repositories/docs";
import type { DocsField, DocsFieldValue, DocsNode, DocsSupertag } from "../types/api";

export const LEDGER_ENTRY_TAG_KEY = "ledger_entry";
export const LEDGER_BUDGET_TAG_KEY = "ledger_budget";
export const LEDGER_ROOT_SYSTEM_KEY = "ledger_root";

export const LEDGER_CATEGORIES = [
  "食費",
  "日用品",
  "交通費",
  "住居・光熱",
  "通信",
  "趣味・娯楽",
  "交際費",
  "医療・健康",
  "衣服・美容",
  "教育・書籍",
  "旅行・イベント",
  "給与・収入",
  "その他",
] as const;

export const BUDGET_CATEGORIES = [
  "全体",
  "食費",
  "日用品",
  "交通費",
  "住居・光熱",
  "通信",
  "趣味・娯楽",
  "交際費",
  "医療・健康",
  "衣服・美容",
  "教育・書籍",
  "旅行・イベント",
  "その他",
] as const;

export const PAYMENT_METHODS = [
  "現金",
  "クレジットカード",
  "電子マネー",
  "QR決済",
  "口座振替",
  "その他",
] as const;

export const ACCENT_PRESETS = [
  { id: "emerald", label: "エメラルド", hex: "#10b981" },
  { id: "sky", label: "スカイ", hex: "#0ea5e9" },
  { id: "violet", label: "バイオレット", hex: "#8b5cf6" },
  { id: "rose", label: "ローズ", hex: "#f43f5e" },
  { id: "amber", label: "アンバー", hex: "#f59e0b" },
  { id: "slate", label: "スレート", hex: "#64748b" },
] as const;

export type LocalLedgerEntry = {
  id: string;
  title: string;
  date: string;
  amount: number;
  kind: "支出" | "収入";
  category: string;
  merchant: string;
  payment_method: string;
  memo: string;
  related_node_id: string | null;
  dedupe_key: string | null;
  created_at: string | null;
  updated_at: string | null;
};

export type LocalLedgerBudget = {
  id: string;
  month: string;
  category: string;
  amount: number;
  is_default: boolean;
};

export type LocalCategorySummary = {
  category: string;
  amount: number;
  count: number;
  share_pct: number;
  budget: number | null;
  remaining: number | null;
};

export type LocalDailyPoint = {
  date: string;
  expense: number;
  income: number;
  count: number;
  level: number;
};

export type LocalMonthlyTrendPoint = {
  month: string;
  income: number;
  expense: number;
  balance: number;
};

export type LocalLedgerSummary = {
  month: string;
  prev_month: string;
  income: number;
  expense: number;
  balance: number;
  count: number;
  prev_income: number;
  prev_expense: number;
  prev_balance: number;
  expense_diff: number;
  expense_diff_pct: number | null;
  overall_budget: number | null;
  overall_remaining: number | null;
  categories: LocalCategorySummary[];
  daily: LocalDailyPoint[];
  monthly_trend: LocalMonthlyTrendPoint[];
  budgets: LocalLedgerBudget[];
  accent_color: string;
  schema_ready: boolean;
};

export type LocalDailyLedger = {
  date: string;
  expense: number;
  income: number;
  balance: number;
  count: number;
  entries: LocalLedgerEntry[];
};

export function formatYen(amount: number, opts?: { signed?: boolean }): string {
  const intAmount = Math.trunc(Math.round(amount));
  const absFormatted = Math.abs(intAmount).toLocaleString("ja-JP");
  if (opts?.signed) {
    if (intAmount > 0) return `+¥${absFormatted}`;
    if (intAmount < 0) return `-¥${absFormatted}`;
    return "¥0";
  }
  return intAmount < 0 ? `-¥${absFormatted}` : `¥${absFormatted}`;
}

export function currentMonthLocal(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

export function todayDateLocal(): string {
  const now = new Date();
  return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

export function shiftMonthStr(month: string, delta: number): string {
  const match = /^(\d{4})-(\d{2})$/.exec(month);
  if (!match) return month;
  const total = Number(match[1]) * 12 + (Number(match[2]) - 1) + delta;
  const year = Math.floor(total / 12);
  const mon = ((total % 12) + 12) % 12;
  return `${String(year).padStart(4, "0")}-${String(mon + 1).padStart(2, "0")}`;
}

export function formatMonthLabel(month: string): string {
  const match = /^(\d{4})-(\d{2})$/.exec(month);
  if (!match) return month;
  return `${Number(match[1])}年${Number(match[2])}月`;
}

function fieldValueToInt(fv: DocsFieldValue | undefined): number {
  if (!fv) return 0;
  if (typeof fv.value_number === "number" && Number.isFinite(fv.value_number)) {
    return Math.round(fv.value_number);
  }
  if (typeof fv.value_json === "number" && Number.isFinite(fv.value_json)) {
    return Math.round(fv.value_json);
  }
  const text = String(fv.value_text ?? fv.value_json ?? "").replace(/[,¥￥円\s]/g, "");
  if (/^-?\d+$/.test(text)) return Number.parseInt(text, 10);
  return 0;
}

function fieldValueToString(fv: DocsFieldValue | undefined): string {
  if (!fv) return "";
  if (typeof fv.value_text === "string" && fv.value_text.trim()) return fv.value_text.trim();
  if (typeof fv.value_datetime === "string" && fv.value_datetime.trim()) return fv.value_datetime.trim().slice(0, 10);
  if (typeof fv.value_json === "string" && fv.value_json.trim()) return fv.value_json.trim();
  return "";
}

function fieldValueToDate(fv: DocsFieldValue | undefined, fallbackNode: DocsNode): string {
  if (fv?.value_datetime && /^\d{4}-\d{2}-\d{2}/.test(fv.value_datetime)) {
    return fv.value_datetime.slice(0, 10);
  }
  const s = fieldValueToString(fv).slice(0, 10);
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) return s;
  if (fallbackNode.day_date && /^\d{4}-\d{2}-\d{2}/.test(fallbackNode.day_date)) {
    return fallbackNode.day_date.slice(0, 10);
  }
  return (fallbackNode.created_at ?? todayDateLocal()).slice(0, 10);
}

async function resolveLedgerSchema(): Promise<{
  entryTag: DocsSupertag | null;
  entryFields: Record<string, DocsField>;
  budgetTag: DocsSupertag | null;
  budgetFields: Record<string, DocsField>;
}> {
  const tags = await docsRepo.listSupertags();
  const entryTag = tags.find((t) => t.system_key === LEDGER_ENTRY_TAG_KEY) ?? null;
  const budgetTag = tags.find((t) => t.system_key === LEDGER_BUDGET_TAG_KEY) ?? null;
  const tagIds = [entryTag?.id, budgetTag?.id].filter((id): id is string => Boolean(id));
  const fieldMap = tagIds.length > 0 ? await docsRepo.getClipSupertagFields(tagIds) : {};

  const indexFields = (list: DocsField[] | undefined) => {
    const out: Record<string, DocsField> = {};
    for (const f of list ?? []) {
      if (f.system_key) out[f.system_key] = f;
      out[f.name] = f;
    }
    return out;
  };

  return {
    entryTag,
    entryFields: indexFields(entryTag ? fieldMap[entryTag.id] : []),
    budgetTag,
    budgetFields: indexFields(budgetTag ? fieldMap[budgetTag.id] : []),
  };
}

export async function loadLocalLedgerData(): Promise<{
  entries: LocalLedgerEntry[];
  budgets: LocalLedgerBudget[];
  accentColor: string;
  schemaReady: boolean;
}> {
  const { entryTag, entryFields, budgetTag, budgetFields } = await resolveLedgerSchema();
  if (!entryTag) {
    return { entries: [], budgets: [], accentColor: "#10b981", schemaReady: false };
  }

  const allNodes = await docsRepo.listQueryCandidates();
  const entries: LocalLedgerEntry[] = [];
  const budgets: LocalLedgerBudget[] = [];

  for (const node of allNodes) {
    if (node.archived_at) continue;
    const nodeTags = await docsRepo.getNodeTags(node.id);
    const hasEntry = nodeTags.some((t) => t.id === entryTag.id);
    const hasBudget = budgetTag ? nodeTags.some((t) => t.id === budgetTag.id) : false;
    if (!hasEntry && !hasBudget) continue;

    const fvs = await docsRepo.getNodeFieldValues(node.id);
    const byFieldId = new Map<string, DocsFieldValue>();
    for (const row of fvs) { if (row.value) byFieldId.set(row.field.id, row.value); }

    if (hasEntry) {
      const getFv = (key: string) => {
        const f = entryFields[key];
        return f ? byFieldId.get(f.id) : undefined;
      };
      const kindRaw = fieldValueToString(getFv("ledger_kind")) || "支出";
      const kind: "支出" | "収入" = kindRaw === "収入" ? "収入" : "支出";
      const relFv = getFv("ledger_related_node");
      entries.push({
        id: node.id,
        title: node.title || "",
        date: fieldValueToDate(getFv("ledger_date"), node),
        amount: fieldValueToInt(getFv("ledger_amount")),
        kind,
        category: fieldValueToString(getFv("ledger_category")) || "その他",
        merchant: fieldValueToString(getFv("ledger_merchant")),
        payment_method: fieldValueToString(getFv("ledger_payment_method")),
        memo: node.description || "",
        related_node_id: relFv?.target_node_id ?? (fieldValueToString(relFv) || null),
        dedupe_key: fieldValueToString(getFv("ledger_dedupe_key")) || null,
        created_at: node.created_at ?? null,
        updated_at: node.updated_at ?? null,
      });
    }

    if (hasBudget && budgetTag) {
      const getFv = (key: string) => {
        const f = budgetFields[key];
        return f ? byFieldId.get(f.id) : undefined;
      };
      const monthVal = fieldValueToString(getFv("ledger_budget_month")) || "default";
      const catVal = fieldValueToString(getFv("ledger_budget_category")) || "全体";
      budgets.push({
        id: node.id,
        month: monthVal,
        category: catVal,
        amount: fieldValueToInt(getFv("ledger_budget_amount")),
        is_default: monthVal === "default",
      });
    }
  }

  entries.sort((a, b) => b.date.localeCompare(a.date) || (b.created_at ?? "").localeCompare(a.created_at ?? ""));

  const cfg = entryTag.config_json && typeof entryTag.config_json === "object"
    ? (entryTag.config_json as Record<string, unknown>)
    : {};
  const accentColor =
    (typeof cfg.accent_color === "string" && cfg.accent_color)
    || entryTag.color
    || "#10b981";

  return { entries, budgets, accentColor, schemaReady: true };
}

export function buildLocalLedgerSummary(
  month: string,
  entries: LocalLedgerEntry[],
  allBudgets: LocalLedgerBudget[],
  accentColor: string,
  schemaReady: boolean,
): LocalLedgerSummary {
  const prevMonth = shiftMonthStr(month, -1);
  const trendMonths = [-5, -4, -3, -2, -1, 0].map((d) => shiftMonthStr(month, d));

  // Resolve effective budgets for target month (month-specific overrides default)
  const budgetByCat = new Map<string, LocalLedgerBudget>();
  for (const b of allBudgets) {
    if (b.month !== month && b.month !== "default") continue;
    const existing = budgetByCat.get(b.category);
    if (existing && existing.month === month && b.month === "default") continue;
    budgetByCat.set(b.category, b);
  }
  const effectiveBudgets = Array.from(budgetByCat.values()).sort((a, b) =>
    (a.category === "全体" ? -1 : 0) - (b.category === "全体" ? -1 : 0) || a.category.localeCompare(b.category, "ja"),
  );

  let income = 0;
  let expense = 0;
  let count = 0;
  let prevIncome = 0;
  let prevExpense = 0;

  const catExpense = new Map<string, number>();
  const catCount = new Map<string, number>();
  const dayExpense = new Map<string, number>();
  const dayIncome = new Map<string, number>();
  const dayCount = new Map<string, number>();
  const trendInc = new Map<string, number>();
  const trendExp = new Map<string, number>();

  for (const e of entries) {
    const eMonth = e.date.slice(0, 7);
    const amt = Math.trunc(Math.round(e.amount));
    if (eMonth === month) {
      count += 1;
      dayCount.set(e.date, (dayCount.get(e.date) ?? 0) + 1);
      if (e.kind === "収入") {
        income += amt;
        dayIncome.set(e.date, (dayIncome.get(e.date) ?? 0) + amt);
      } else {
        expense += amt;
        catExpense.set(e.category, (catExpense.get(e.category) ?? 0) + amt);
        catCount.set(e.category, (catCount.get(e.category) ?? 0) + 1);
        dayExpense.set(e.date, (dayExpense.get(e.date) ?? 0) + amt);
      }
    } else if (eMonth === prevMonth) {
      if (e.kind === "収入") prevIncome += amt;
      else prevExpense += amt;
    }

    if (trendMonths.includes(eMonth)) {
      if (e.kind === "収入") trendInc.set(eMonth, (trendInc.get(eMonth) ?? 0) + amt);
      else trendExp.set(eMonth, (trendExp.get(eMonth) ?? 0) + amt);
    }
  }

  const allCats = new Set<string>([...catExpense.keys()]);
  for (const cat of budgetByCat.keys()) {
    if (cat !== "全体") allCats.add(cat);
  }
  const categories: LocalCategorySummary[] = Array.from(allCats)
    .map((category) => {
      const amount = catExpense.get(category) ?? 0;
      const bObj = budgetByCat.get(category);
      const budget = bObj ? bObj.amount : null;
      return {
        category,
        amount,
        count: catCount.get(category) ?? 0,
        share_pct: expense > 0 ? Math.round((amount * 1000) / expense) / 10 : 0,
        budget,
        remaining: budget !== null ? budget - amount : null,
      };
    })
    .sort((a, b) => b.amount - a.amount || a.category.localeCompare(b.category, "ja"));

  const [yStr, mStr] = month.split("-");
  const daysInMonth = new Date(Number(yStr), Number(mStr), 0).getDate();
  let maxDayExp = 0;
  for (const val of dayExpense.values()) {
    if (val > maxDayExp) maxDayExp = val;
  }
  const daily: LocalDailyPoint[] = [];
  for (let d = 1; d <= daysInMonth; d += 1) {
    const key = `${month}-${String(d).padStart(2, "0")}`;
    const dExp = dayExpense.get(key) ?? 0;
    const dInc = dayIncome.get(key) ?? 0;
    const dCnt = dayCount.get(key) ?? 0;
    const ratio = maxDayExp > 0 ? dExp / maxDayExp : 0;
    const level = dExp <= 0 ? 0 : ratio <= 0.25 ? 1 : ratio <= 0.5 ? 2 : ratio <= 0.75 ? 3 : 4;
    daily.push({ date: key, expense: dExp, income: dInc, count: dCnt, level });
  }

  const monthly_trend: LocalMonthlyTrendPoint[] = trendMonths.map((m) => {
    const inc = trendInc.get(m) ?? 0;
    const exp = trendExp.get(m) ?? 0;
    return { month: m, income: inc, expense: exp, balance: inc - exp };
  });

  const overallBudget = budgetByCat.get("全体")?.amount ?? null;
  const expenseDiff = expense - prevExpense;
  const expenseDiffPct = prevExpense > 0 ? Math.round((expenseDiff * 1000) / prevExpense) / 10 : null;

  return {
    month,
    prev_month: prevMonth,
    income,
    expense,
    balance: income - expense,
    count,
    prev_income: prevIncome,
    prev_expense: prevExpense,
    prev_balance: prevIncome - prevExpense,
    expense_diff: expenseDiff,
    expense_diff_pct: expenseDiffPct,
    overall_budget: overallBudget,
    overall_remaining: overallBudget !== null ? overallBudget - expense : null,
    categories,
    daily,
    monthly_trend,
    budgets: effectiveBudgets,
    accent_color: accentColor,
    schema_ready: schemaReady,
  };
}

export async function getLocalDailyLedger(dayDate: string): Promise<LocalDailyLedger> {
  const normalized = dayDate.slice(0, 10);
  const { entries } = await loadLocalLedgerData();
  const dayEntries = entries.filter((e) => e.date === normalized);
  const expense = dayEntries.filter((e) => e.kind !== "収入").reduce((s, e) => s + e.amount, 0);
  const income = dayEntries.filter((e) => e.kind === "収入").reduce((s, e) => s + e.amount, 0);
  return {
    date: normalized,
    expense,
    income,
    balance: income - expense,
    count: dayEntries.length,
    entries: dayEntries,
  };
}

export async function createLocalLedgerEntry(input: {
  title: string;
  amount: number;
  date: string;
  kind: "支出" | "収入";
  category: string;
  merchant?: string;
  payment_method?: string;
  memo?: string;
  dedupe_key?: string;
}): Promise<string> {
  const { entryTag, entryFields } = await resolveLedgerSchema();
  if (!entryTag) {
    throw new Error("家計簿のスーパータグ定義がまだ同期されていません。オンライン時に一度同期してください。");
  }
  const intAmount = input.amount;
  if (!input.title.trim()) throw new Error("取引内容を入力してください");
  if (!Number.isSafeInteger(intAmount) || intAmount <= 0) throw new Error("金額は1円以上の整数で入力してください");

  if (input.dedupe_key?.trim()) {
    const existing = await loadLocalLedgerData();
    const dup = existing.entries.find((e) => e.dedupe_key === input.dedupe_key?.trim());
    if (dup) return dup.id;
  }

  const rootNode = await docsRepo.getNodeBySystemKey(LEDGER_ROOT_SYSTEM_KEY);
  const created = await docsRepo.createNode({
    parentId: rootNode?.id ?? null,
    workspaceId: entryTag.workspace_id ?? undefined,
    title: input.title.trim(),
    description: (input.memo ?? "").trim(),
  });

  await docsRepo.addTag(created.id, { supertagId: entryTag.id });
  if (entryFields.ledger_date) await docsRepo.setField(created.id, entryFields.ledger_date.id, input.date);
  if (entryFields.ledger_amount) await docsRepo.setField(created.id, entryFields.ledger_amount.id, intAmount);
  if (entryFields.ledger_kind) await docsRepo.setField(created.id, entryFields.ledger_kind.id, input.kind);
  if (entryFields.ledger_category) await docsRepo.setField(created.id, entryFields.ledger_category.id, input.category || "その他");
  if (entryFields.ledger_merchant && input.merchant?.trim()) {
    await docsRepo.setField(created.id, entryFields.ledger_merchant.id, input.merchant.trim());
  }
  if (entryFields.ledger_payment_method && input.payment_method?.trim()) {
    await docsRepo.setField(created.id, entryFields.ledger_payment_method.id, input.payment_method.trim());
  }
  if (entryFields.ledger_dedupe_key && input.dedupe_key?.trim()) {
    await docsRepo.setField(created.id, entryFields.ledger_dedupe_key.id, input.dedupe_key.trim());
  }

  return created.id;
}

export async function updateLocalLedgerEntry(
  nodeId: string,
  input: {
    title: string;
    amount: number;
    date: string;
    kind: "支出" | "収入";
    category: string;
    merchant?: string;
    payment_method?: string;
    memo?: string;
  },
): Promise<void> {
  const { entryFields } = await resolveLedgerSchema();
  const intAmount = input.amount;
  if (!input.title.trim()) throw new Error("取引内容を入力してください");
  if (!Number.isSafeInteger(intAmount) || intAmount <= 0) throw new Error("金額は1円以上の整数で入力してください");

  await docsRepo.updateNode(nodeId, {
    title: input.title.trim(),
    description: (input.memo ?? "").trim(),
  });
  if (entryFields.ledger_date) await docsRepo.setField(nodeId, entryFields.ledger_date.id, input.date);
  if (entryFields.ledger_amount) await docsRepo.setField(nodeId, entryFields.ledger_amount.id, intAmount);
  if (entryFields.ledger_kind) await docsRepo.setField(nodeId, entryFields.ledger_kind.id, input.kind);
  if (entryFields.ledger_category) await docsRepo.setField(nodeId, entryFields.ledger_category.id, input.category || "その他");
  if (entryFields.ledger_merchant) {
    await docsRepo.setField(nodeId, entryFields.ledger_merchant.id, (input.merchant ?? "").trim() || null);
  }
  if (entryFields.ledger_payment_method) {
    await docsRepo.setField(nodeId, entryFields.ledger_payment_method.id, (input.payment_method ?? "").trim() || null);
  }
}

export async function deleteLocalLedgerEntry(nodeId: string): Promise<void> {
  await docsRepo.archiveNode(nodeId);
}

export async function upsertLocalLedgerBudget(input: {
  category: string;
  amount: number;
  month: string;
}): Promise<void> {
  const { budgetTag, budgetFields } = await resolveLedgerSchema();
  if (!budgetTag) {
    throw new Error("家計簿予算のスーパータグ定義がまだ同期されていません。オンライン時に一度同期してください。");
  }
  const intAmount = input.amount;
  if (!Number.isSafeInteger(intAmount) || intAmount < 0) throw new Error("予算額は0以上の整数で入力してください");

  const { budgets } = await loadLocalLedgerData();
  const existing = budgets.find((b) => b.month === input.month && b.category === input.category);
  const title = `${input.month === "default" ? "既定" : input.month} ${input.category} 予算`;

  let targetId: string;
  if (existing) {
    targetId = existing.id;
    await docsRepo.updateNode(targetId, { title });
  } else {
    const rootNode = await docsRepo.getNodeBySystemKey(LEDGER_ROOT_SYSTEM_KEY);
    const created = await docsRepo.createNode({
      parentId: rootNode?.id ?? null,
      workspaceId: budgetTag.workspace_id ?? undefined,
      title,
    });
    targetId = created.id;
    await docsRepo.addTag(targetId, { supertagId: budgetTag.id });
  }

  if (budgetFields.ledger_budget_month) await docsRepo.setField(targetId, budgetFields.ledger_budget_month.id, input.month);
  if (budgetFields.ledger_budget_category) await docsRepo.setField(targetId, budgetFields.ledger_budget_category.id, input.category);
  if (budgetFields.ledger_budget_amount) await docsRepo.setField(targetId, budgetFields.ledger_budget_amount.id, intAmount);
}
