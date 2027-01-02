"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  ArrowDownCircle,
  ArrowUpCircle,
  Calendar as CalendarIcon,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Image as ImageIcon,
  Pencil,
  PiggyBank,
  Plus,
  Receipt,
  Search,
  Settings2,
  Trash2,
  Upload,
  Wallet,
  X,
} from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { AppSelect } from "@/components/ui/app-select";
import { cn } from "@/lib/utils";
import { withBasePath } from "@/lib/base-path";
import type { components } from "@/lib/api-types.gen";
import type { DocsNode } from "./types";
import { nodeText } from "./docs-workspace-shared";
import {
  CHART_PALETTE,
  currentMonthJst,
  formatMonthLabel,
  formatYen,
  shiftMonthStr,
  todayDateJst,
  type CategoryAggregate,
} from "./supertag-views/aggregation";
import {
  AttachmentGallery,
  CalendarHeatmap,
  CategoryBreakdownCard,
  ComparisonBarChart,
  MetricCard,
  RecordTimeline,
  ShareDonutChart,
  SupertagAccentPicker,
  TrendLineChart,
} from "./supertag-views/widgets";

type LedgerSummary = components["schemas"]["LedgerSummary"];
type LedgerEntry = components["schemas"]["LedgerEntry"];
type LedgerEntryList = components["schemas"]["LedgerEntryList"];
type LedgerEntryMutationResult = components["schemas"]["LedgerEntryMutationResult"];
type LedgerBudget = components["schemas"]["LedgerBudget"];

const LEDGER_CATEGORIES = [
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

const BUDGET_CATEGORIES = [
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

const PAYMENT_METHODS = [
  "現金",
  "クレジットカード",
  "電子マネー",
  "QR決済",
  "口座振替",
  "その他",
] as const;

async function ledgerApi<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(withBasePath(`/api/python-proxy${path}`), {
    credentials: "include",
    cache: "no-store",
    ...init,
    headers: {
      ...(init?.body instanceof FormData ? {} : { "Content-Type": "application/json" }),
      ...(init?.headers ?? {}),
    },
  });
  if (!response.ok) {
    const errBody = await response.json().catch(() => null);
    const detail = errBody && typeof errBody.detail === "string" ? errBody.detail : `リクエストに失敗しました (${response.status})`;
    throw new Error(detail);
  }
  return response.json() as Promise<T>;
}

type LedgerTab = "summary" | "calendar" | "entries" | "budgets";

type EntryFormState = {
  id: string | null;
  title: string;
  amount: string;
  date: string;
  kind: "支出" | "収入";
  category: string;
  merchant: string;
  payment_method: string;
  memo: string;
  related_node_id: string;
};

function emptyForm(defaultDate?: string): EntryFormState {
  return {
    id: null,
    title: "",
    amount: "",
    date: defaultDate || todayDateJst(),
    kind: "支出",
    category: "食費",
    merchant: "",
    payment_method: "",
    memo: "",
    related_node_id: "",
  };
}

export function SupertagLedger({
  nodes = [],
  readOnly = false,
  onOpenNode,
  onUpdateAccentColor,
}: {
  nodes?: DocsNode[];
  readOnly?: boolean;
  onOpenNode: (nodeId: string) => void;
  onUpdateAccentColor?: (supertagId: string, hex: string) => Promise<void> | void;
}) {
  const [month, setMonth] = useState(currentMonthJst);
  const [tab, setTab] = useState<LedgerTab>("summary");
  const [summary, setSummary] = useState<LedgerSummary | null>(null);
  const [entries, setEntries] = useState<LedgerEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [accentColor, setAccentColor] = useState("#10b981");
  const [showThemePicker, setShowThemePicker] = useState(false);

  // Calendar selection
  const [selectedDate, setSelectedDate] = useState<string | null>(null);

  // Entries filters
  const [searchQuery, setSearchQuery] = useState("");
  const [kindFilter, setKindFilter] = useState<"" | "支出" | "収入">("");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [paymentFilter, setPaymentFilter] = useState("");
  const [showReceiptsGallery, setShowReceiptsGallery] = useState(false);

  // Modals
  const [formOpen, setFormOpen] = useState(false);
  const [form, setForm] = useState<EntryFormState>(() => emptyForm());
  const [receiptFile, setReceiptFile] = useState<File | null>(null);
  const [saving, setSaving] = useState(false);
  const [lightboxUrl, setLightboxUrl] = useState<{ url: string; caption: string } | null>(null);

  // Budget inline editor
  const [budgetCat, setBudgetCat] = useState("全体");
  const [budgetAmount, setBudgetAmount] = useState("");
  const [budgetScope, setBudgetScope] = useState<"month" | "default">("month");
  const [savingBudget, setSavingBudget] = useState(false);

  const fileInputRef = useRef<HTMLInputElement | null>(null);
  const createKey = useRef<string | null>(null);

  const [refreshSeq, setRefreshSeq] = useState(0);
  const loadMonthData = useCallback(async (_targetMonth?: string) => {
    setRefreshSeq((n) => n + 1);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    Promise.all([
      ledgerApi<LedgerSummary>(`/api/docs/supertag-apps/ledger/summary?month=${encodeURIComponent(month)}`, { signal: controller.signal }),
      ledgerApi<LedgerEntryList>(`/api/docs/supertag-apps/ledger/entries?month=${encodeURIComponent(month)}&limit=500`, { signal: controller.signal }),
    ])
      .then(([sumRes, entRes]) => {
        if (controller.signal.aborted) return;
        setError("");
        setSummary(sumRes);
        setEntries(entRes.items ?? []);
        if (sumRes.accent_color) setAccentColor(sumRes.accent_color);
        setLoading(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) return;
        setError(err instanceof Error ? err.message : "家計簿データの読み込みに失敗しました");
        setLoading(false);
      });
    return () => controller.abort();
  }, [month, refreshSeq]);

  const categoryItems: CategoryAggregate[] = useMemo(() => {
    if (!summary) return [];
    return summary.categories.map((cat, idx) => ({
      category: cat.category,
      amount: cat.amount,
      count: cat.count,
      sharePct: cat.share_pct,
      color: CHART_PALETTE[idx % CHART_PALETTE.length],
      budget: cat.budget,
      remaining: cat.remaining,
      utilizationPct: cat.utilization_pct,
    }));
  }, [summary]);

  const filteredEntries = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return entries.filter((item) => {
      if (kindFilter && item.kind !== kindFilter) return false;
      if (categoryFilter && item.category !== categoryFilter) return false;
      if (paymentFilter && item.payment_method !== paymentFilter) return false;
      if (q) {
        const hay = `${item.title} ${item.category} ${item.merchant} ${item.payment_method} ${item.memo} ${item.related_node_title ?? ""}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [entries, kindFilter, categoryFilter, paymentFilter, searchQuery]);

  const groupedFilteredEntries = useMemo(() => {
    const map = new Map<string, LedgerEntry[]>();
    for (const item of filteredEntries) {
      const list = map.get(item.date) ?? [];
      list.push(item);
      map.set(item.date, list);
    }
    return Array.from(map.entries())
      .sort((a, b) => b[0].localeCompare(a[0]))
      .map(([date, items]) => {
        const dayExpense = items.filter((i) => i.kind !== "収入").reduce((s, i) => s + i.amount, 0);
        const dayIncome = items.filter((i) => i.kind === "収入").reduce((s, i) => s + i.amount, 0);
        const parts: string[] = [];
        if (dayExpense > 0) parts.push(`支出 ${formatYen(dayExpense)}`);
        if (dayIncome > 0) parts.push(`収入 ${formatYen(dayIncome)}`);
        return { date, headerRight: parts.join(" / "), items };
      });
  }, [filteredEntries]);

  const selectedDayEntries = useMemo(() => {
    if (!selectedDate) return [];
    return entries.filter((e) => e.date === selectedDate);
  }, [entries, selectedDate]);

  const allReceipts = useMemo(() => {
    return entries.flatMap((entry) =>
      (entry.receipts ?? []).map((r) => ({
        id: r.id,
        url: withBasePath(`/api/python-proxy${r.url}`),
        caption: entry.title,
        subcaption: `${entry.date} ・ ${formatYen(entry.amount)}`,
      })),
    );
  }, [entries]);

  const selectableNodes = useMemo(
    () => nodes.filter((n) => !n.archived_at && n.node_type === "node" && n.title.trim()).slice(0, 150),
    [nodes],
  );

  const openCreateForm = (presetDate?: string) => {
    createKey.current = crypto.randomUUID();
    setForm(emptyForm(presetDate));
    setReceiptFile(null);
    setFormOpen(true);
  };

  const openEditForm = (entry: LedgerEntry) => {
    setForm({
      id: entry.id,
      title: entry.title,
      amount: String(entry.amount),
      date: entry.date,
      kind: entry.kind,
      category: entry.category,
      merchant: entry.merchant,
      payment_method: entry.payment_method,
      memo: entry.memo,
      related_node_id: entry.related_node_id ?? "",
    });
    setReceiptFile(null);
    setFormOpen(true);
  };

  const handleSubmitEntry = async () => {
    if (saving || readOnly) return;
    const cleanTitle = form.title.trim();
    const parsedAmount = Number(form.amount.replace(/[,¥￥円\s]/g, ""));
    if (!cleanTitle) {
      toast.error("取引内容を入力してください");
      return;
    }
    if (!Number.isSafeInteger(parsedAmount) || parsedAmount <= 0) {
      toast.error("金額は1円以上の整数で入力してください");
      return;
    }
    setSaving(true);
    try {
      let savedEntry: LedgerEntry;
      if (form.id) {
        const res = await ledgerApi<LedgerEntryMutationResult>(
          `/api/docs/supertag-apps/ledger/entries/${encodeURIComponent(form.id)}`,
          {
            method: "PATCH",
            body: JSON.stringify({
              title: cleanTitle,
              amount: parsedAmount,
              date: form.date,
              kind: form.kind,
              category: form.category,
              merchant: form.merchant.trim(),
              payment_method: form.payment_method,
              memo: form.memo.trim(),
              related_node_id: form.related_node_id || null,
              clear_related_node: !form.related_node_id,
            }),
          },
        );
        savedEntry = res.entry;
        toast.success("取引を更新しました");
      } else {
        const res = await ledgerApi<LedgerEntryMutationResult>("/api/docs/supertag-apps/ledger/entries", {
          method: "POST",
          body: JSON.stringify({
            dedupe_key: createKey.current ??= crypto.randomUUID(),
            title: cleanTitle,
            amount: parsedAmount,
            date: form.date,
            kind: form.kind,
            category: form.category,
            merchant: form.merchant.trim(),
            payment_method: form.payment_method,
            memo: form.memo.trim(),
            related_node_id: form.related_node_id || null,
          }),
        });
        savedEntry = res.entry;
        // A failed receipt upload must retry the existing entry, not create another.
        setForm((previous) => ({ ...previous, id: res.entry.id }));
        toast.success("取引を記録しました");
      }

      if (receiptFile) {
        const fd = new FormData();
        fd.append("file", receiptFile);
        await ledgerApi(`/api/docs/supertag-apps/ledger/entries/${encodeURIComponent(savedEntry.id)}/receipts`, {
          method: "POST",
          body: fd,
        });
      }

      setFormOpen(false);
      setReceiptFile(null);
      const targetMonth = form.date.slice(0, 7);
      if (targetMonth !== month) setMonth(targetMonth);
      else await loadMonthData(month);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "保存に失敗しました");
    } finally {
      setSaving(false);
    }
  };

  const handleDeleteEntry = async (entry: LedgerEntry) => {
    if (readOnly) return;
    if (!window.confirm(`「${entry.title}」（${formatYen(entry.amount)}）を削除しますか？`)) return;
    try {
      await ledgerApi(`/api/docs/supertag-apps/ledger/entries/${encodeURIComponent(entry.id)}`, {
        method: "DELETE",
      });
      toast.success("取引を削除しました");
      await loadMonthData(month);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "削除に失敗しました");
    }
  };

  const handleSaveBudget = async () => {
    if (savingBudget || readOnly) return;
    const parsed = Number(budgetAmount.replace(/[,¥￥円\s]/g, ""));
    if (!Number.isSafeInteger(parsed) || parsed < 0) {
      toast.error("予算額は0以上の整数で入力してください");
      return;
    }
    setSavingBudget(true);
    try {
      await ledgerApi<LedgerBudget>("/api/docs/supertag-apps/ledger/budgets", {
        method: "PUT",
        body: JSON.stringify({
          category: budgetCat,
          amount: parsed,
          month: budgetScope === "default" ? "default" : month,
        }),
      });
      toast.success(`${budgetCat}の予算を保存しました`);
      setBudgetAmount("");
      await loadMonthData(month);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : "予算の保存に失敗しました");
    } finally {
      setSavingBudget(false);
    }
  };

  const handleChangeAccent = async (hex: string) => {
    setAccentColor(hex);
    if (summary?.supertag_id && onUpdateAccentColor) {
      try {
        await onUpdateAccentColor(summary.supertag_id, hex);
      } catch {
        // Optimistic preview remains usable even if persistence is read-only.
      }
    }
  };

  const renderEntryRow = (entry: LedgerEntry) => {
    const isIncome = entry.kind === "収入";
    return (
      <div
        key={entry.id}
        className="group flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border/70 bg-card/95 px-3.5 py-2.5 transition-colors hover:border-border"
      >
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <div
            className={cn(
              "grid size-9 shrink-0 place-items-center rounded-xl text-xs font-semibold",
              isIncome
                ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                : "bg-muted text-foreground",
            )}
          >
            {isIncome ? <ArrowUpCircle className="size-4" /> : <ArrowDownCircle className="size-4" />}
          </div>
          <div className="min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2">
              <span className="truncate text-sm font-medium text-foreground">{entry.title}</span>
              <span className="rounded-full bg-muted px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
                {entry.category}
              </span>
              {entry.payment_method ? (
                <span className="rounded-full border border-border/70 px-2 py-0.5 text-[11px] text-muted-foreground">
                  {entry.payment_method}
                </span>
              ) : null}
            </div>
            <div className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{entry.date}</span>
              {entry.merchant ? <span>・{entry.merchant}</span> : null}
              {entry.related_node_id && entry.related_node_title ? (
                <button
                  type="button"
                  onClick={() => onOpenNode(entry.related_node_id!)}
                  className="inline-flex items-center gap-1 text-primary hover:underline"
                >
                  #{entry.related_node_title}
                </button>
              ) : null}
              {entry.memo ? <span className="truncate">・{entry.memo}</span> : null}
            </div>
          </div>
        </div>

        <div className="flex shrink-0 items-center gap-2">
          {entry.receipts && entry.receipts.length > 0 ? (
            <button
              type="button"
              title="レシートを表示"
              onClick={() =>
                setLightboxUrl({
                  url: withBasePath(`/api/python-proxy${entry.receipts![0].url}`),
                  caption: `${entry.title} (${entry.date})`,
                })
              }
              className="inline-flex items-center gap-1 rounded-lg border border-border/70 px-2 py-1 text-[11px] text-muted-foreground hover:bg-accent hover:text-foreground"
            >
              <Receipt className="size-3.5" />
              {entry.receipts.length}
            </button>
          ) : null}
          <span
            className={cn(
              "min-w-20 text-right text-sm font-bold tabular-nums",
              isIncome ? "text-emerald-600 dark:text-emerald-400" : "text-foreground",
            )}
          >
            {isIncome ? `+${formatYen(entry.amount)}` : formatYen(entry.amount)}
          </span>
          <div className="flex items-center gap-0.5">
            {!readOnly ? (
              <>
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  className="size-7"
                  aria-label="取引を編集"
                  onClick={() => openEditForm(entry)}
                >
                  <Pencil className="size-3.5" />
                </Button>
                <Button
                  type="button"
                  size="icon"
                  variant="ghost"
                  className="size-7 text-muted-foreground hover:text-destructive"
                  aria-label="取引を削除"
                  onClick={() => void handleDeleteEntry(entry)}
                >
                  <Trash2 className="size-3.5" />
                </Button>
              </>
            ) : null}
            <Button
              type="button"
              size="icon"
              variant="ghost"
              className="size-7"
              title="元のDocsノードを開く"
              aria-label="元のDocsノードを開く"
              onClick={() => onOpenNode(entry.id)}
            >
              <ExternalLink className="size-3.5" />
            </Button>
          </div>
        </div>
      </div>
    );
  };

  const expenseDeltaLabel = useMemo(() => {
    if (!summary) return undefined;
    const diff = summary.expense_diff;
    if (summary.prev_expense === 0 && diff === 0) return "前月比 ±0円";
    const sign = diff > 0 ? "+" : "";
    const pct = summary.expense_diff_pct != null ? ` (${sign}${summary.expense_diff_pct.toFixed(1)}%)` : "";
    return `前月比 ${formatYen(diff, { signed: true })}${pct}`;
  }, [summary]);

  return (
    <div className="space-y-5">
      {/* Top Bar */}
      <div
        className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs"
        style={{ borderTopWidth: "3px", borderTopColor: accentColor }}
      >
        <div className="flex items-center gap-2">
          <Button
            type="button"
            size="icon"
            variant="outline"
            className="size-8 rounded-xl"
            aria-label="前の月へ"
            onClick={() => {
              setMonth((m) => shiftMonthStr(m, -1));
              setSelectedDate(null);
            }}
          >
            <ChevronLeft className="size-4" />
          </Button>
          <div className="min-w-28 text-center text-base font-bold tracking-tight">
            {formatMonthLabel(month)}
          </div>
          <Button
            type="button"
            size="icon"
            variant="outline"
            className="size-8 rounded-xl"
            aria-label="次の月へ"
            onClick={() => {
              setMonth((m) => shiftMonthStr(m, 1));
              setSelectedDate(null);
            }}
          >
            <ChevronRight className="size-4" />
          </Button>
          {month !== currentMonthJst() ? (
            <Button
              type="button"
              size="sm"
              variant="ghost"
              className="h-8 text-xs"
              onClick={() => {
                setMonth(currentMonthJst());
                setSelectedDate(null);
              }}
            >
              今月
            </Button>
          ) : null}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {showThemePicker ? (
            <SupertagAccentPicker value={accentColor} onChange={(hex) => void handleChangeAccent(hex)} disabled={readOnly} />
          ) : null}
          <Button
            type="button"
            size="icon"
            variant="ghost"
            className="size-8 rounded-xl"
            title="テーマカラー設定"
            aria-label="テーマカラー設定"
            onClick={() => setShowThemePicker((v) => !v)}
          >
            <Settings2 className="size-4" />
          </Button>
          {!readOnly ? (
            <Button
              type="button"
              size="sm"
              className="rounded-xl text-white shadow-xs"
              style={{ backgroundColor: accentColor }}
              onClick={() => openCreateForm()}
            >
              <Plus className="mr-1 size-4" />
              記録を追加
            </Button>
          ) : null}
        </div>
      </div>

      {/* Navigation Tabs */}
      <div className="flex flex-wrap gap-1.5 rounded-2xl border border-border/60 bg-muted/40 p-1">
        {(
          [
            { id: "summary", label: "サマリー", icon: Wallet },
            { id: "calendar", label: "カレンダー", icon: CalendarIcon },
            { id: "entries", label: `明細 (${entries.length})`, icon: Receipt },
            { id: "budgets", label: "予算", icon: PiggyBank },
          ] as const
        ).map((item) => {
          const Icon = item.icon;
          const active = tab === item.id;
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => setTab(item.id)}
              className={cn(
                "flex flex-1 items-center justify-center gap-1.5 rounded-xl px-3 py-2 text-xs font-semibold transition-all sm:flex-none",
                active
                  ? "bg-background text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground",
              )}
            >
              <Icon className="size-3.5" style={active ? { color: accentColor } : undefined} />
              {item.label}
            </button>
          );
        })}
      </div>

      {error ? (
        <div role="alert" className="rounded-xl border border-destructive/40 bg-destructive/10 p-3 text-xs text-destructive">
          {error}
        </div>
      ) : null}

      {loading && !summary ? (
        <div className="rounded-2xl border border-border/60 bg-card/80 p-10 text-center text-sm text-muted-foreground">
          読み込み中...
        </div>
      ) : null}

      {/* TAB 1: SUMMARY */}
      {tab === "summary" && summary ? (
        <div className="space-y-5">
          <div className="grid gap-3 sm:grid-cols-3">
            <MetricCard
              label="今月の支出"
              value={formatYen(summary.expense)}
              deltaLabel={expenseDeltaLabel}
              deltaTone={summary.expense_diff > 0 ? "negative" : summary.expense_diff < 0 ? "positive" : "neutral"}
              subtext={`${summary.count}件の記録`}
              accentColor={accentColor}
              icon={<ArrowDownCircle className="size-4" />}
            />
            <MetricCard
              label="今月の収入"
              value={formatYen(summary.income)}
              subtext={`前月 ${formatYen(summary.prev_income)}`}
              accentColor="#0ea5e9"
              icon={<ArrowUpCircle className="size-4" />}
            />
            <MetricCard
              label="月間収支"
              value={formatYen(summary.balance, { signed: true })}
              deltaLabel={
                summary.overall_budget != null
                  ? `予算残 ${formatYen(summary.overall_remaining ?? 0)}`
                  : undefined
              }
              deltaTone={
                summary.overall_remaining != null
                  ? summary.overall_remaining < 0
                    ? "negative"
                    : "positive"
                  : "neutral"
              }
              subtext={summary.overall_budget != null ? `全体予算 ${formatYen(summary.overall_budget)}` : `前月収支 ${formatYen(summary.prev_balance, { signed: true })}`}
              accentColor={summary.balance >= 0 ? "#10b981" : "#f43f5e"}
              icon={<Wallet className="size-4" />}
            />
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <CategoryBreakdownCard
              title="カテゴリ別支出"
              items={categoryItems}
              onSelectCategory={(cat) => {
                setCategoryFilter(cat);
                setTab("entries");
              }}
              emptyLabel="この月の支出はまだありません"
            />
            <ShareDonutChart
              title="支出カテゴリ割合"
              items={categoryItems}
              centerLabel="合計支出"
              centerValue={formatYen(summary.expense)}
            />
          </div>

          <div className="grid gap-4 lg:grid-cols-2">
            <TrendLineChart
              title="月別支出・収入推移（直近6か月）"
              data={summary.monthly_trend.map((pt) => ({
                label: `${Number(pt.month.slice(5))}月`,
                expense: pt.expense,
                income: pt.income,
              }))}
              series={[
                { key: "expense", label: "支出", color: "#f43f5e" },
                { key: "income", label: "収入", color: accentColor },
              ]}
            />
            <ComparisonBarChart
              title="月別収支比較"
              data={summary.monthly_trend.map((pt) => ({
                label: `${Number(pt.month.slice(5))}月`,
                expense: pt.expense,
                income: pt.income,
              }))}
              series={[
                { key: "income", label: "収入", color: accentColor },
                { key: "expense", label: "支出", color: "#f59e0b" },
              ]}
            />
          </div>
        </div>
      ) : null}

      {/* TAB 2: CALENDAR & HEATMAP */}
      {tab === "calendar" && summary ? (
        <div className="grid gap-4 lg:grid-cols-[minmax(0,1.2fr)_minmax(0,1fr)]">
          <CalendarHeatmap
            month={month}
            days={summary.daily}
            selectedDate={selectedDate}
            onSelectDate={(d) => setSelectedDate(d)}
            accentColor={accentColor}
          />
          <div className="rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold">
                {selectedDate ? `${selectedDate} の明細` : "日付を選択してください"}
              </h3>
              {selectedDate && !readOnly ? (
                <Button type="button" size="sm" variant="outline" className="h-7 rounded-lg text-xs" onClick={() => openCreateForm(selectedDate)}>
                  <Plus className="mr-1 size-3.5" />
                  この日に記録
                </Button>
              ) : null}
            </div>
            {!selectedDate ? (
              <p className="py-10 text-center text-xs text-muted-foreground">
                左のカレンダーから日付をクリックすると、その日の取引明細が表示されます。
              </p>
            ) : selectedDayEntries.length === 0 ? (
              <p className="py-10 text-center text-xs text-muted-foreground">
                この日の記録はありません。
              </p>
            ) : (
              <div className="space-y-2">
                {selectedDayEntries.map(renderEntryRow)}
              </div>
            )}
          </div>
        </div>
      ) : null}

      {/* TAB 3: ENTRIES & RECEIPTS */}
      {tab === "entries" ? (
        <div className="space-y-4">
          <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-border/70 bg-card/95 p-3 shadow-xs">
            <div className="relative min-w-44 flex-1">
              <Search className="pointer-events-none absolute left-2.5 top-2.5 size-4 text-muted-foreground" />
              <Input
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="内容・店舗・メモを検索..."
                aria-label="取引を検索"
                className="h-9 rounded-xl pl-8 text-xs"
              />
            </div>
            <AppSelect
              value={kindFilter}
              onChange={(e) => setKindFilter(e.target.value as "" | "支出" | "収入")}
              className="h-9 rounded-xl border bg-background px-2.5 text-xs"
              aria-label="区分で絞り込み"
            >
              <option value="">すべての区分</option>
              <option value="支出">支出</option>
              <option value="収入">収入</option>
            </AppSelect>
            <AppSelect
              value={categoryFilter}
              onChange={(e) => setCategoryFilter(e.target.value)}
              className="h-9 rounded-xl border bg-background px-2.5 text-xs"
              aria-label="カテゴリで絞り込み"
            >
              <option value="">すべてのカテゴリ</option>
              {LEDGER_CATEGORIES.map((c) => (
                <option key={c} value={c}>{c}</option>
              ))}
            </AppSelect>
            <AppSelect
              value={paymentFilter}
              onChange={(e) => setPaymentFilter(e.target.value)}
              className="h-9 rounded-xl border bg-background px-2.5 text-xs"
              aria-label="支払い方法で絞り込み"
            >
              <option value="">すべての支払方法</option>
              {PAYMENT_METHODS.map((m) => (
                <option key={m} value={m}>{m}</option>
              ))}
            </AppSelect>
            <Button
              type="button"
              size="sm"
              variant={showReceiptsGallery ? "secondary" : "outline"}
              className="h-9 rounded-xl text-xs"
              onClick={() => setShowReceiptsGallery((v) => !v)}
            >
              <ImageIcon className="mr-1 size-3.5" />
              レシート ({allReceipts.length})
            </Button>
          </div>

          {showReceiptsGallery ? (
            <AttachmentGallery
              images={allReceipts}
              emptyLabel="この月のレシート画像はありません"
              onSelect={(img) => setLightboxUrl({ url: img.url, caption: img.caption })}
            />
          ) : (
            <RecordTimeline
              groups={groupedFilteredEntries}
              emptyLabel="条件に一致する取引はありません"
              renderItem={renderEntryRow}
            />
          )}
        </div>
      ) : null}

      {/* TAB 4: BUDGETS */}
      {tab === "budgets" && summary ? (
        <div className="space-y-4">
          {!readOnly ? (
            <div className="rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs">
              <h3 className="mb-3 text-sm font-semibold">予算を設定・更新</h3>
              <div className="grid gap-2 sm:grid-cols-[150px_140px_140px_auto]">
                <AppSelect
                  value={budgetCat}
                  onChange={(e) => setBudgetCat(e.target.value)}
                  className="h-9 rounded-xl border bg-background px-2.5 text-xs"
                  aria-label="予算カテゴリ"
                >
                  {BUDGET_CATEGORIES.map((c) => (
                    <option key={c} value={c}>{c}</option>
                  ))}
                </AppSelect>
                <Input
                  type="number"
                  min={0}
                  step={1000}
                  value={budgetAmount}
                  onChange={(e) => setBudgetAmount(e.target.value)}
                  placeholder="金額 (円)"
                  aria-label="予算額"
                  className="h-9 rounded-xl text-xs"
                />
                <AppSelect
                  value={budgetScope}
                  onChange={(e) => setBudgetScope(e.target.value as "month" | "default")}
                  className="h-9 rounded-xl border bg-background px-2.5 text-xs"
                  aria-label="適用範囲"
                >
                  <option value="month">{formatMonthLabel(month)}のみ</option>
                  <option value="default">毎月の既定予算</option>
                </AppSelect>
                <Button
                  type="button"
                  size="sm"
                  className="h-9 rounded-xl text-white"
                  style={{ backgroundColor: accentColor }}
                  disabled={savingBudget || !budgetAmount.trim()}
                  onClick={() => void handleSaveBudget()}
                >
                  {savingBudget ? "保存中..." : "予算を保存"}
                </Button>
              </div>
            </div>
          ) : null}

          <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {summary.overall_budget != null ? (
              <div className="rounded-2xl border-2 border-border bg-card p-4 shadow-xs">
                <div className="flex items-center justify-between text-xs font-semibold">
                  <span>全体予算</span>
                  <span className="tabular-nums text-muted-foreground">{formatYen(summary.overall_budget)}</span>
                </div>
                <div className="mt-2 text-xl font-bold tabular-nums">
                  {formatYen(summary.expense)}
                  <span className="ml-1.5 text-xs font-normal text-muted-foreground">使用</span>
                </div>
                <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-muted">
                  <div
                    className="h-full rounded-full"
                    style={{
                      width: `${Math.min(100, summary.overall_budget > 0 ? Math.round((summary.expense / summary.overall_budget) * 100) : 0)}%`,
                      backgroundColor: (summary.overall_remaining ?? 0) < 0 ? "#f43f5e" : accentColor,
                    }}
                  />
                </div>
                <div className="mt-1.5 text-xs tabular-nums text-muted-foreground">
                  {(summary.overall_remaining ?? 0) < 0
                    ? `${formatYen(Math.abs(summary.overall_remaining ?? 0))} 超過`
                    : `残り ${formatYen(summary.overall_remaining ?? 0)}`}
                </div>
              </div>
            ) : null}

            {summary.categories
              .filter((c) => c.budget != null)
              .map((cat) => {
                const over = (cat.remaining ?? 0) < 0;
                const pct = cat.budget && cat.budget > 0 ? Math.min(100, Math.round((cat.amount / cat.budget) * 100)) : 0;
                return (
                  <div key={cat.category} className="rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs">
                    <div className="flex items-center justify-between text-xs font-semibold">
                      <span>{cat.category}</span>
                      <span className="tabular-nums text-muted-foreground">{formatYen(cat.budget ?? 0)}</span>
                    </div>
                    <div className="mt-2 text-lg font-bold tabular-nums">{formatYen(cat.amount)}</div>
                    <div className="mt-2 h-2 w-full overflow-hidden rounded-full bg-muted">
                      <div
                        className="h-full rounded-full"
                        style={{ width: `${pct}%`, backgroundColor: over ? "#f43f5e" : accentColor }}
                      />
                    </div>
                    <div className={cn("mt-1.5 text-xs tabular-nums", over ? "font-medium text-rose-600 dark:text-rose-400" : "text-muted-foreground")}>
                      {over ? `${formatYen(Math.abs(cat.remaining ?? 0))} 超過` : `残り ${formatYen(cat.remaining ?? 0)}`}
                    </div>
                  </div>
                );
              })}

            {summary.overall_budget == null && summary.categories.every((c) => c.budget == null) ? (
              <div className="col-span-full rounded-2xl border border-dashed border-border/70 p-8 text-center text-xs text-muted-foreground">
                まだ予算が設定されていません。上のフォームまたはチャット（「趣味の月間予算を3万円にして」）から設定できます。
              </div>
            ) : null}
          </div>
        </div>
      ) : null}

      {/* ADD / EDIT ENTRY MODAL */}
      {formOpen ? (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
          role="dialog"
          aria-modal="true"
          aria-label={form.id ? "取引を編集" : "取引を記録"}
        >
          <div className="max-h-[90vh] w-full max-w-lg overflow-auto rounded-2xl border border-border bg-background p-5 shadow-xl space-y-4">
            <div className="flex items-center justify-between">
              <h2 className="text-base font-bold">{form.id ? "取引を編集" : "取引を記録"}</h2>
              <Button type="button" size="icon" variant="ghost" className="size-8" onClick={() => setFormOpen(false)}>
                <X className="size-4" />
              </Button>
            </div>

            <div className="grid grid-cols-2 gap-2 rounded-xl bg-muted/50 p-1">
              {(["支出", "収入"] as const).map((k) => (
                <button
                  key={k}
                  type="button"
                  onClick={() =>
                    setForm((cur) => ({
                      ...cur,
                      kind: k,
                      category: k === "収入" ? "給与・収入" : cur.category === "給与・収入" ? "食費" : cur.category,
                    }))
                  }
                  className={cn(
                    "rounded-lg py-1.5 text-xs font-semibold transition-all",
                    form.kind === k ? "bg-background text-foreground shadow-xs" : "text-muted-foreground",
                  )}
                >
                  {k}
                </button>
              ))}
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1 text-xs">
                <span className="font-medium text-muted-foreground">金額 (円) *</span>
                <Input
                  type="number"
                  min={1}
                  step={1}
                  value={form.amount}
                  onChange={(e) => setForm((c) => ({ ...c, amount: e.target.value }))}
                  placeholder="例: 1200"
                  className="rounded-xl text-base font-bold tabular-nums"
                  autoFocus
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-medium text-muted-foreground">取引日 *</span>
                <Input
                  type="date"
                  value={form.date}
                  onChange={(e) => setForm((c) => ({ ...c, date: e.target.value }))}
                  className="rounded-xl"
                />
              </label>
            </div>

            <label className="block space-y-1 text-xs">
              <span className="font-medium text-muted-foreground">取引内容 *</span>
              <Input
                value={form.title}
                onChange={(e) => setForm((c) => ({ ...c, title: e.target.value }))}
                placeholder="例: 昼食（ラーメン）"
                className="rounded-xl"
              />
            </label>

            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1 text-xs">
                <span className="font-medium text-muted-foreground">カテゴリ</span>
                <AppSelect
                  value={form.category}
                  onChange={(e) => setForm((c) => ({ ...c, category: e.target.value }))}
                  className="h-9 w-full rounded-xl border bg-background px-2.5 text-xs"
                >
                  {LEDGER_CATEGORIES.map((c) => (
                    <option key={c} value={c}>{c}</option>
                  ))}
                </AppSelect>
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-medium text-muted-foreground">支払い方法</span>
                <AppSelect
                  value={form.payment_method}
                  onChange={(e) => setForm((c) => ({ ...c, payment_method: e.target.value }))}
                  className="h-9 w-full rounded-xl border bg-background px-2.5 text-xs"
                >
                  <option value="">未指定</option>
                  {PAYMENT_METHODS.map((m) => (
                    <option key={m} value={m}>{m}</option>
                  ))}
                </AppSelect>
              </label>
            </div>

            <div className="grid gap-3 sm:grid-cols-2">
              <label className="space-y-1 text-xs">
                <span className="font-medium text-muted-foreground">店舗・購入先</span>
                <Input
                  value={form.merchant}
                  onChange={(e) => setForm((c) => ({ ...c, merchant: e.target.value }))}
                  placeholder="例: セブン-イレブン"
                  className="rounded-xl"
                />
              </label>
              <label className="space-y-1 text-xs">
                <span className="font-medium text-muted-foreground">関連Docsノード</span>
                <AppSelect
                  value={form.related_node_id}
                  onChange={(e) => setForm((c) => ({ ...c, related_node_id: e.target.value }))}
                  className="h-9 w-full rounded-xl border bg-background px-2.5 text-xs"
                >
                  <option value="">なし</option>
                  {selectableNodes.map((n) => (
                    <option key={n.id} value={n.id}>{nodeText(n)}</option>
                  ))}
                </AppSelect>
              </label>
            </div>

            <label className="block space-y-1 text-xs">
              <span className="font-medium text-muted-foreground">補足メモ</span>
              <Input
                value={form.memo}
                onChange={(e) => setForm((c) => ({ ...c, memo: e.target.value }))}
                placeholder="任意のメモ"
                className="rounded-xl"
              />
            </label>

            <div className="space-y-1 text-xs">
              <span className="font-medium text-muted-foreground">レシート画像</span>
              <div className="flex items-center gap-2">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept="image/*"
                  className="hidden"
                  onChange={(e) => setReceiptFile(e.target.files?.[0] ?? null)}
                />
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  className="rounded-xl text-xs"
                  onClick={() => fileInputRef.current?.click()}
                >
                  <Upload className="mr-1.5 size-3.5" />
                  {receiptFile ? receiptFile.name : "画像を選択"}
                </Button>
                {receiptFile ? (
                  <Button type="button" size="sm" variant="ghost" onClick={() => setReceiptFile(null)}>
                    解除
                  </Button>
                ) : null}
              </div>
            </div>

            <div className="flex justify-end gap-2 pt-2">
              <Button type="button" variant="ghost" onClick={() => setFormOpen(false)}>
                キャンセル
              </Button>
              <Button
                type="button"
                disabled={saving}
                className="rounded-xl text-white"
                style={{ backgroundColor: accentColor }}
                onClick={() => void handleSubmitEntry()}
              >
                {saving ? "保存中..." : form.id ? "更新する" : "記録する"}
              </Button>
            </div>
          </div>
        </div>
      ) : null}

      {/* RECEIPT LIGHTBOX */}
      {lightboxUrl ? (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 p-4 backdrop-blur-xs"
          onClick={() => setLightboxUrl(null)}
        >
          <div className="relative max-h-[90vh] max-w-3xl overflow-hidden rounded-2xl bg-background p-3 shadow-2xl" onClick={(e) => e.stopPropagation()}>
            <div className="mb-2 flex items-center justify-between gap-4">
              <span className="truncate text-xs font-medium">{lightboxUrl.caption}</span>
              <Button type="button" size="icon" variant="ghost" className="size-7" onClick={() => setLightboxUrl(null)}>
                <X className="size-4" />
              </Button>
            </div>
            <img src={lightboxUrl.url} alt={lightboxUrl.caption} className="max-h-[78vh] w-auto rounded-xl object-contain" />
          </div>
        </div>
      ) : null}
    </div>
  );
}
