"use client";

import type { ReactNode } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Line,
  LineChart,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Palette } from "lucide-react";
import { cn } from "@/lib/utils";
import {
  CHART_PALETTE,
  SUPERTAG_ACCENT_PRESETS,
  formatYen,
  type CategoryAggregate,
  type DailyAggregate,
} from "./aggregation";

/** 1. 数値・集計カード */
export function MetricCard({
  label,
  value,
  subtext,
  deltaLabel,
  deltaTone = "neutral",
  icon,
  accentColor,
  className,
}: {
  label: string;
  value: string;
  subtext?: string;
  deltaLabel?: string;
  deltaTone?: "positive" | "negative" | "neutral";
  icon?: ReactNode;
  accentColor?: string;
  className?: string;
}) {
  return (
    <div
      className={cn(
        "relative overflow-hidden rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs transition-colors hover:border-border",
        className,
      )}
    >
      {accentColor ? (
        <span
          aria-hidden="true"
          className="pointer-events-none absolute inset-x-0 top-0 h-1 opacity-85"
          style={{ backgroundColor: accentColor }}
        />
      ) : null}
      <div className="flex items-start justify-between gap-2">
        <span className="text-xs font-medium text-muted-foreground">{label}</span>
        {icon ? <span className="text-muted-foreground/80">{icon}</span> : null}
      </div>
      <div className="mt-2 text-2xl font-bold tracking-tight tabular-nums text-foreground">
        {value}
      </div>
      {(deltaLabel || subtext) ? (
        <div className="mt-1.5 flex flex-wrap items-center gap-2 text-xs">
          {deltaLabel ? (
            <span
              className={cn(
                "inline-flex items-center rounded-full px-2 py-0.5 font-medium tabular-nums",
                deltaTone === "positive" && "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300",
                deltaTone === "negative" && "bg-rose-500/15 text-rose-700 dark:text-rose-300",
                deltaTone === "neutral" && "bg-muted text-muted-foreground",
              )}
            >
              {deltaLabel}
            </span>
          ) : null}
          {subtext ? <span className="text-muted-foreground">{subtext}</span> : null}
        </div>
      ) : null}
    </div>
  );
}

/** 2. カテゴリ別集計カード */
export function CategoryBreakdownCard({
  title = "カテゴリ別内訳",
  items,
  formatValue = (v) => formatYen(v),
  onSelectCategory,
  emptyLabel = "データがありません",
}: {
  title?: string;
  items: CategoryAggregate[];
  formatValue?: (value: number) => string;
  onSelectCategory?: (category: string) => void;
  emptyLabel?: string;
}) {
  return (
    <div className="rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs">
      <h3 className="mb-3 text-sm font-semibold text-foreground">{title}</h3>
      {items.length === 0 ? (
        <p className="py-6 text-center text-xs text-muted-foreground">{emptyLabel}</p>
      ) : (
        <div className="space-y-3">
          {items.map((item, idx) => {
            const color = item.color || CHART_PALETTE[idx % CHART_PALETTE.length];
            const overBudget = item.budget != null && item.budget > 0 && item.amount > item.budget;
            const barWidth = item.budget && item.budget > 0
              ? Math.min(100, Math.round((item.amount / item.budget) * 100))
              : Math.min(100, Math.max(2, Math.round(item.sharePct)));
            return (
              <button
                key={item.category}
                type="button"
                onClick={() => onSelectCategory?.(item.category)}
                className={cn(
                  "block w-full rounded-xl p-1.5 text-left transition-colors",
                  onSelectCategory && "hover:bg-accent/50",
                )}
              >
                <div className="flex items-center justify-between gap-2 text-xs">
                  <div className="flex min-w-0 items-center gap-2">
                    <span className="size-2.5 shrink-0 rounded-full" style={{ backgroundColor: color }} />
                    <span className="truncate font-medium text-foreground">{item.category}</span>
                    <span className="text-[11px] text-muted-foreground">{item.count}件</span>
                  </div>
                  <div className="flex shrink-0 items-baseline gap-2 tabular-nums">
                    <span className="font-semibold text-foreground">{formatValue(item.amount)}</span>
                    <span className="w-10 text-right text-[11px] text-muted-foreground">
                      {item.sharePct.toFixed(1)}%
                    </span>
                  </div>
                </div>
                <div className="mt-1.5 h-2 w-full overflow-hidden rounded-full bg-muted/70">
                  <div
                    className="h-full rounded-full transition-all"
                    style={{
                      width: `${barWidth}%`,
                      backgroundColor: overBudget ? "#f43f5e" : color,
                    }}
                  />
                </div>
                {item.budget != null && item.budget > 0 ? (
                  <div className="mt-1 flex items-center justify-between text-[11px] tabular-nums text-muted-foreground">
                    <span>予算 {formatValue(item.budget)}</span>
                    <span className={cn(overBudget && "font-medium text-rose-600 dark:text-rose-400")}>
                      {overBudget
                        ? `${formatValue(item.amount - item.budget)} 超過`
                        : `残り ${formatValue(item.budget - item.amount)}`}
                    </span>
                  </div>
                ) : null}
              </button>
            );
          })}
        </div>
      )}
    </div>
  );
}

/** 3. 折れ線グラフ */
export function TrendLineChart({
  title,
  data,
  series,
  xKey = "label",
  formatY = (v) => formatYen(v),
}: {
  title: string;
  data: Array<Record<string, string | number>>;
  series: Array<{ key: string; label: string; color: string }>;
  xKey?: string;
  formatY?: (value: number) => string;
}) {
  return (
    <div className="rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs">
      <h3 className="mb-3 text-sm font-semibold text-foreground">{title}</h3>
      {data.length === 0 ? (
        <p className="py-10 text-center text-xs text-muted-foreground">データがありません</p>
      ) : (
        <div className="h-56 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={data} margin={{ top: 8, right: 12, left: 4, bottom: 4 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="currentColor" className="opacity-15" />
              <XAxis dataKey={xKey} tick={{ fontSize: 11 }} stroke="currentColor" className="opacity-60" />
              <YAxis
                tick={{ fontSize: 11 }}
                width={64}
                stroke="currentColor"
                className="opacity-60"
                tickFormatter={(val: number) => (val >= 10000 ? `${Math.round(val / 1000)}k` : String(val))}
              />
              <Tooltip
                formatter={(val) => formatY(Number(val ?? 0))}
                contentStyle={{
                  borderRadius: "12px",
                  border: "1px solid var(--border)",
                  backgroundColor: "var(--card)",
                  color: "var(--foreground)",
                  fontSize: "12px",
                }}
              />
              {series.map((s) => (
                <Line
                  key={s.key}
                  type="monotone"
                  dataKey={s.key}
                  name={s.label}
                  stroke={s.color}
                  strokeWidth={2.5}
                  dot={{ r: 3.5 }}
                  activeDot={{ r: 5 }}
                />
              ))}
            </LineChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}

/** 4. 棒グラフ */
export function ComparisonBarChart({
  title,
  data,
  series,
  xKey = "label",
  formatY = (v) => formatYen(v),
}: {
  title: string;
  data: Array<Record<string, string | number>>;
  series: Array<{ key: string; label: string; color: string }>;
  xKey?: string;
  formatY?: (value: number) => string;
}) {
  return (
    <div className="rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs">
      <h3 className="mb-3 text-sm font-semibold text-foreground">{title}</h3>
      {data.length === 0 ? (
        <p className="py-10 text-center text-xs text-muted-foreground">データがありません</p>
      ) : (
        <div className="h-56 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={data} margin={{ top: 8, right: 12, left: 4, bottom: 4 }}>
              <CartesianGrid strokeDasharray="3 3" stroke="currentColor" className="opacity-15" />
              <XAxis dataKey={xKey} tick={{ fontSize: 11 }} stroke="currentColor" className="opacity-60" />
              <YAxis
                tick={{ fontSize: 11 }}
                width={64}
                stroke="currentColor"
                className="opacity-60"
                tickFormatter={(val: number) => (val >= 10000 ? `${Math.round(val / 1000)}k` : String(val))}
              />
              <Tooltip
                formatter={(val) => formatY(Number(val ?? 0))}
                contentStyle={{
                  borderRadius: "12px",
                  border: "1px solid var(--border)",
                  backgroundColor: "var(--card)",
                  color: "var(--foreground)",
                  fontSize: "12px",
                }}
              />
              {series.map((s) => (
                <Bar key={s.key} dataKey={s.key} name={s.label} fill={s.color} radius={[6, 6, 0, 0]} maxBarSize={32} />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </div>
      )}
    </div>
  );
}

/** 5. 円グラフ（ドーナツグラフ） */
export function ShareDonutChart({
  title = "構成比",
  items,
  centerLabel,
  centerValue,
  formatValue = (v) => formatYen(v),
}: {
  title?: string;
  items: CategoryAggregate[];
  centerLabel?: string;
  centerValue?: string;
  formatValue?: (value: number) => string;
}) {
  const positiveItems = items.filter((item) => item.amount > 0);
  return (
    <div className="rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs">
      <h3 className="mb-3 text-sm font-semibold text-foreground">{title}</h3>
      {positiveItems.length === 0 ? (
        <p className="py-10 text-center text-xs text-muted-foreground">データがありません</p>
      ) : (
        <div className="relative h-56 w-full">
          <ResponsiveContainer width="100%" height="100%">
            <PieChart>
              <Pie
                data={positiveItems}
                dataKey="amount"
                nameKey="category"
                innerRadius="58%"
                outerRadius="84%"
                paddingAngle={2}
              >
                {positiveItems.map((entry, idx) => (
                  <Cell key={entry.category} fill={entry.color || CHART_PALETTE[idx % CHART_PALETTE.length]} />
                ))}
              </Pie>
              <Tooltip
                formatter={(val) => formatValue(Number(val ?? 0))}
                contentStyle={{
                  borderRadius: "12px",
                  border: "1px solid var(--border)",
                  backgroundColor: "var(--card)",
                  color: "var(--foreground)",
                  fontSize: "12px",
                }}
              />
            </PieChart>
          </ResponsiveContainer>
          {(centerLabel || centerValue) ? (
            <div className="pointer-events-none absolute inset-0 flex flex-col items-center justify-center text-center">
              {centerLabel ? <span className="text-[11px] text-muted-foreground">{centerLabel}</span> : null}
              {centerValue ? <span className="text-base font-bold tabular-nums text-foreground">{centerValue}</span> : null}
            </div>
          ) : null}
        </div>
      )}
    </div>
  );
}

const WEEKDAYS_JA = ["日", "月", "火", "水", "木", "金", "土"] as const;

/** 6 & 7. カレンダー & ヒートマップ */
export function CalendarHeatmap({
  month,
  days,
  selectedDate,
  onSelectDate,
  accentColor = "#10b981",
  formatAmount = (v) => (v > 0 ? formatYen(v) : ""),
}: {
  month: string;
  days: DailyAggregate[];
  selectedDate: string | null;
  onSelectDate: (date: string) => void;
  accentColor?: string;
  formatAmount?: (value: number) => string;
}) {
  const [yStr, mStr] = month.split("-");
  const firstWeekday = new Date(Number(yStr), Number(mStr) - 1, 1).getDay();
  const leadingBlanks = Array.from({ length: Number.isFinite(firstWeekday) ? firstWeekday : 0 });

  const levelOpacity = (level: number) => {
    if (level <= 0) return 0;
    if (level === 1) return 0.14;
    if (level === 2) return 0.28;
    if (level === 3) return 0.45;
    return 0.65;
  };

  return (
    <div className="rounded-2xl border border-border/70 bg-card/95 p-4 shadow-xs">
      <div className="mb-2 grid grid-cols-7 gap-1 text-center text-[11px] font-medium text-muted-foreground">
        {WEEKDAYS_JA.map((w, idx) => (
          <div
            key={w}
            className={cn(
              idx === 0 && "text-rose-500/90",
              idx === 6 && "text-sky-500/90",
            )}
          >
            {w}
          </div>
        ))}
      </div>
      <div className="grid grid-cols-7 gap-1.5">
        {leadingBlanks.map((_, i) => (
          <div key={`blank-${i}`} className="min-h-14 rounded-xl" />
        ))}
        {days.map((day) => {
          const dayNum = Number(day.date.slice(8, 10));
          const isSelected = selectedDate === day.date;
          const opacity = levelOpacity(day.level);
          return (
            <button
              key={day.date}
              type="button"
              onClick={() => onSelectDate(day.date)}
              className={cn(
                "relative flex min-h-14 flex-col justify-between rounded-xl border p-1.5 text-left transition-all",
                isSelected
                  ? "border-foreground/70 ring-2 ring-primary/40"
                  : "border-border/60 hover:border-border",
              )}
              style={{
                backgroundColor: opacity > 0 ? `${accentColor}${Math.round(opacity * 255).toString(16).padStart(2, "0")}` : undefined,
              }}
            >
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold tabular-nums text-foreground">{dayNum}</span>
                {day.count > 0 ? (
                  <span className="rounded-full bg-background/80 px-1 text-[10px] tabular-nums text-muted-foreground">
                    {day.count}
                  </span>
                ) : null}
              </div>
              <div className="truncate text-[10px] font-medium tabular-nums text-foreground/90">
                {day.expense > 0 ? formatAmount(day.expense) : day.income > 0 ? `+${formatAmount(day.income)}` : ""}
              </div>
            </button>
          );
        })}
      </div>
      <div className="mt-3 flex items-center justify-end gap-1.5 text-[11px] text-muted-foreground">
        <span>少</span>
        {[0, 1, 2, 3, 4].map((lvl) => {
          const op = levelOpacity(lvl);
          return (
            <span
              key={lvl}
              className="size-3 rounded-xs border border-border/60"
              style={{
                backgroundColor: op > 0 ? `${accentColor}${Math.round(op * 255).toString(16).padStart(2, "0")}` : undefined,
              }}
            />
          );
        })}
        <span>多</span>
      </div>
    </div>
  );
}

/** 8. タイムライン */
export function RecordTimeline<T>({
  groups,
  renderItem,
  emptyLabel = "記録がありません",
}: {
  groups: Array<{ date: string; headerRight?: string; items: T[] }>;
  renderItem: (item: T) => ReactNode;
  emptyLabel?: string;
}) {
  if (groups.length === 0) {
    return (
      <div className="rounded-2xl border border-dashed border-border/70 p-8 text-center text-xs text-muted-foreground">
        {emptyLabel}
      </div>
    );
  }
  return (
    <div className="space-y-4">
      {groups.map((group) => (
        <div key={group.date} className="space-y-2">
          <div className="flex items-center justify-between border-b border-border/60 pb-1 text-xs font-semibold text-muted-foreground">
            <span>{group.date}</span>
            {group.headerRight ? <span className="tabular-nums">{group.headerRight}</span> : null}
          </div>
          <div className="space-y-2 pl-2 border-l-2 border-border/60">
            {group.items.map((item, idx) => (
              <div key={idx}>{renderItem(item)}</div>
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}

/** 9. 画像ギャラリー */
export function AttachmentGallery({
  images,
  onSelect,
  emptyLabel = "画像がありません",
}: {
  images: Array<{ id: string; url: string; caption: string; subcaption?: string }>;
  onSelect?: (image: { id: string; url: string; caption: string; subcaption?: string }) => void;
  emptyLabel?: string;
}) {
  if (images.length === 0) {
    return (
      <div className="rounded-2xl border border-dashed border-border/70 p-8 text-center text-xs text-muted-foreground">
        {emptyLabel}
      </div>
    );
  }
  return (
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 md:grid-cols-4">
      {images.map((img) => (
        <button
          key={img.id}
          type="button"
          onClick={() => onSelect?.(img)}
          className="group overflow-hidden rounded-xl border border-border/70 bg-card text-left transition-all hover:border-primary/50 hover:shadow-sm"
        >
          <div className="aspect-square w-full overflow-hidden bg-muted/40">
            <img
              src={img.url}
              alt={img.caption}
              loading="lazy"
              className="size-full object-cover transition-transform duration-200 group-hover:scale-105"
            />
          </div>
          <div className="p-2">
            <div className="truncate text-xs font-medium text-foreground">{img.caption}</div>
            {img.subcaption ? (
              <div className="truncate text-[11px] text-muted-foreground">{img.subcaption}</div>
            ) : null}
          </div>
        </button>
      ))}
    </div>
  );
}

/** 10. Supertagアクセントカラー設定ピッカー */
export function SupertagAccentPicker({
  value,
  onChange,
  disabled = false,
}: {
  value: string;
  onChange: (hex: string) => void;
  disabled?: boolean;
}) {
  return (
    <div className="flex items-center gap-1.5 rounded-full border border-border/70 bg-card/90 px-2.5 py-1">
      <Palette className="size-3.5 text-muted-foreground" />
      {SUPERTAG_ACCENT_PRESETS.map((preset) => {
        const active = value.toLowerCase() === preset.hex.toLowerCase();
        return (
          <button
            key={preset.id}
            type="button"
            disabled={disabled}
            title={preset.label}
            aria-label={`テーマカラー: ${preset.label}`}
            onClick={() => onChange(preset.hex)}
            className={cn(
              "size-4 rounded-full transition-transform hover:scale-110 disabled:opacity-50",
              active && "ring-2 ring-foreground ring-offset-2 ring-offset-background",
            )}
            style={{ backgroundColor: preset.hex }}
          />
        );
      })}
    </div>
  );
}
