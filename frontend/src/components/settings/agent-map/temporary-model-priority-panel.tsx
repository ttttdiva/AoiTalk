"use client";

import { useEffect, useState } from "react";
import { GripVertical, Plus, X, Search, Pencil, ListFilter, ChevronUp, ChevronDown, Workflow, Copy, CalendarClock } from "lucide-react";
import { AppSelect } from "@/components/ui/app-select";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { HelpPopover } from "@/components/ui/help-popover";
import { Popover, PopoverContent, PopoverTrigger } from "@/components/ui/popover";
import { formatPriorityDeadline, useLabels, type LedgerEntry, type ModelPriorityRule, type PriorityCreateItem, type Provider, type PriorityUse } from "./agent-map-model";

const priorityUses: PriorityUse[] = ["supervisor", "design", "team_lead", "review", "coding", "research", "worker", "verify", "secretary", "librarian", "aux"];
const priorityLabels: Record<PriorityUse, string> = {...useLabels, coding: "実装", research: "調査・情報収集", worker: "一般作業", verify: "動作検証"};
const activeRule = (rule: ModelPriorityRule) => !!rule.expires_at && Date.parse(rule.expires_at) > Date.now();
const rankedRule = (rule: ModelPriorityRule) => activeRule(rule) && rule.direction === "prefer" && rule.rank != null;
function routeStatus(entry: LedgerEntry | undefined, provider: Provider | undefined): string {
  if (!entry) return "未確認";
  if (!entry.enabled) return "無効";
  if (entry.status_label) return entry.status_label;
  if (provider?.quota?.exhausted_until && Date.parse(provider.quota.exhausted_until) > Date.now()) return "枠切れ";
  if (provider?.quota?.used_ratio != null && provider.quota.used_ratio >= 1 && provider.quota.resets_at && Date.parse(provider.quota.resets_at) > Date.now()) return "枠切れ";
  if (provider?.quota?.recovery_pending) return "クールタイム";
  return provider?.status_label ?? (provider?.available === false ? "サーバーエラー" : provider?.available ? "接続可" : "未確認");
}
const nextRank = (rules: ModelPriorityRule[], use: PriorityUse) => Math.max(0, ...rules.filter(r => r.use === use && r.direction === "prefer").map(r => r.rank ?? 0)) + 1;

type Direction = ModelPriorityRule["direction"];
type Deadline = Pick<PriorityCreateItem, "expires_at" | "until_reset">;
const control = "h-8 min-w-0 rounded-md border border-input bg-transparent px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50";
const days = [["1", "24時間"], ["3", "3日間"], ["7", "7日間"], ["14", "14日間"], ["30", "30日間"], ["month", "今月末まで"], ["reset", "週次リセットまで"], ["custom", "日時を指定"]] as const;
const sortRank = (a: ModelPriorityRule, b: ModelPriorityRule) => (a.rank ?? Infinity) - (b.rank ?? Infinity) || a.ledger_label.localeCompare(b.ledger_label, "ja");
const keyOf = (r: Pick<ModelPriorityRule, "ledger_id" | "use">) => `${r.ledger_id}:${r.use}`;
function toItem(rule: ModelPriorityRule, changes: Partial<PriorityCreateItem> = {}): PriorityCreateItem {
  return { ledger_id: rule.ledger_id, use: rule.use, direction: rule.direction, rank: rule.rank, effort: rule.effort, expires_at: rule.expires_at ?? null, until_reset: rule.until_reset, reason: rule.reason ?? "", replace_rule_id: rule.id, ...changes };
}
function orderItem(rule: ModelPriorityRule, rank: number | null, direction = rule.direction): PriorityCreateItem {
  return { ledger_id: rule.ledger_id, use: rule.use, direction, rank, replace_rule_id: rule.id, order_only: true };
}
function deadlineOf(preset: string, custom: string): Deadline | null {
  const now = new Date();
  if (preset === "reset") return { until_reset: true, expires_at: null };
  let date: Date;
  if (preset === "month") {
    // Calendar dates are interpreted in JST, matching the server deadline display.
    const japan = new Date(now.getTime() + 9 * 3600000);
    date = new Date(Date.UTC(japan.getUTCFullYear(), japan.getUTCMonth() + 1, 1) - 9 * 3600000);
  } else if (preset === "custom") {
    date = new Date(custom + ":00+09:00");
  } else {
    date = new Date(now.getTime() + Number(preset) * 86400000);
  }
  if (!Number.isFinite(date.getTime()) || date <= now || date.getTime() > now.getTime() + 31 * 86400000) return null;
  return { expires_at: date.toISOString(), until_reset: false };
}

function DeadlineInput({ value, onChange, custom, setCustom, keep = false }: { value: string; onChange: (v: string) => void; custom: string; setCustom: (v: string) => void; keep?: boolean }) {
  return <>
    <AppSelect aria-label="優先期間" value={value} onValueChange={onChange}>
      {keep && <option value="keep">現在の期限を維持</option>}
      {days.map(([id, label]) => <option key={id} value={id}>{label}</option>)}
    </AppSelect>
    {value === "custom" && <label className="flex flex-col gap-1 text-xs">期限（日本時間）<input className={control} type="datetime-local" value={custom} onChange={e => setCustom(e.target.value)} /></label>}
  </>;
}
function RuleEdit({ rules, ledger, all, busy, onSave, trigger, label, deadlineOnly = false }: {
  rules: ModelPriorityRule[]; ledger: LedgerEntry[]; all: ModelPriorityRule[]; busy: boolean;
  onSave?: (items: PriorityCreateItem[]) => void; trigger: React.ReactNode; label: string; deadlineOnly?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [model, setModel] = useState("");
  const [use, setUse] = useState<PriorityUse | "">("");
  const [direction, setDirection] = useState<Direction | "">("");
  const [period, setPeriod] = useState("keep");
  const [custom, setCustom] = useState("");
  const [reason, setReason] = useState<string | null>(null);
  const [effort, setEffort] = useState<string | null>(null);
  const reset = () => { setModel(""); setUse(""); setDirection(""); setPeriod("keep"); setCustom(""); setReason(null); setEffort(null); };
  const targetIds = new Set(rules.map(r => r.id));
  const rows = ledger.filter(row => row.enabled);
  const supportedModels = rows;
  const selectedModel = rows.find(row => row.id === (model || rules[0]?.ledger_id));
  const supportedUses = priorityUses;
  const deadline = period === "keep" ? {} : deadlineOf(period, custom);
  const items = rules.map(rule => toItem(rule, {
    ...(model ? { ledger_id: model, effort: null } : {}),
    ...(effort !== null ? { effort: effort || null } : {}),
    ...(use ? { use, ...(use !== rule.use ? { rank: nextRank(all, use) } : {}) } : {}),
    ...(direction ? { direction, ...(direction === "avoid" ? { rank: null, effort: null } : {}) } : {}),
    ...(deadline ?? {}),
    ...(reason !== null ? { reason } : {}),
  }));
  const collision = new Set(items.map(keyOf)).size !== items.length || items.some(item => all.some(rule => !targetIds.has(rule.id) && keyOf(rule) === keyOf(item)));
  const changed = !!(model || use || direction || period !== "keep" || reason !== null || effort !== null);
  if (!onSave) return <span>{trigger}</span>;
  return <Popover open={open} onOpenChange={v => { setOpen(v); if (v) reset(); }}>
    <PopoverTrigger aria-label={label} disabled={busy} className="min-w-0 max-w-full cursor-pointer rounded text-left hover:text-primary focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50">{trigger}</PopoverTrigger>
    <PopoverContent align="start" className="w-80 gap-2">
      <div className="font-medium">{deadlineOnly ? "期限を変更" : rules.length > 1 ? `${rules.length}件を編集` : "優先設定を編集"}</div>
      {!deadlineOnly && <>
        <AppSelect aria-label="変更先モデル" value={model} onValueChange={v => { setModel(v); setUse(""); setEffort(null); }}>
          <option value="">現在のモデルを維持</option>
          {supportedModels.map(row => <option key={row.id} value={row.id}>{row.label}</option>)}
        </AppSelect>
        {rules.length === 1 && <AppSelect aria-label="変更先用途" value={use} onValueChange={v => setUse(v as PriorityUse | "")}>
          <option value="">現在の用途を維持</option>{supportedUses.map(u => <option key={u} value={u}>{priorityLabels[u]}</option>)}
        </AppSelect>}
        <AppSelect aria-label="変更先の優先方向" value={direction} onValueChange={v => setDirection(v as Direction | "")}>
          <option value="">現在の方向を維持</option><option value="prefer">優先</option><option value="avoid">回避</option>
        </AppSelect>
        {rules.length === 1 && direction !== "avoid" && (direction === "prefer" || rules[0].direction === "prefer") && !!selectedModel?.priority_effort_options?.length && <AppSelect aria-label="推論レベル" value={effort ?? (model ? "" : rules[0].effort ?? "")} onValueChange={setEffort}>
          <option value="">既定のEffort</option>{selectedModel.priority_effort_options.map(level => <option key={level} value={level}>{level}</option>)}
        </AppSelect>}
      </>}
      <DeadlineInput value={period} onChange={setPeriod} custom={custom} setCustom={setCustom} keep />
      {!deadlineOnly && <details className="text-xs text-muted-foreground">
        <summary className="cursor-pointer">設定理由</summary>
        <textarea className={control + " mt-1 h-auto w-full resize-y py-1"} rows={3} maxLength={500} aria-label="設定理由" value={reason ?? (rules.length === 1 ? rules[0].reason ?? "" : "")} placeholder={rules.length > 1 ? "空欄のままなら既存の理由を維持" : "任意"} onChange={e => setReason(e.target.value)} />
      </details>}
      {collision && <p role="alert" className="text-xs text-destructive">同じモデル・用途に既存の設定があります。</p>}
      {period !== "keep" && !deadline && <p role="alert" className="text-xs text-destructive">現在から31日以内の日時を指定してください。</p>}
      <div className="flex justify-end gap-1">
        <Button size="sm" variant="ghost" onClick={() => setOpen(false)}>キャンセル</Button>
        <Button size="sm" disabled={busy || !changed || !deadline || collision} onClick={() => { onSave(items); setOpen(false); }}>保存</Button>
      </div>
    </PopoverContent>
  </Popover>;
}

function BulkDeadline({ rules, providers, busy, onSave }: {
  rules: ModelPriorityRule[]; providers: Provider[]; busy: boolean; onSave: (items: PriorityCreateItem[]) => void;
}) {
  const [open, setOpen] = useState(false);
  const [executor, setExecutor] = useState("");
  const [period, setPeriod] = useState("month");
  const [custom, setCustom] = useState("");
  const targets = rules.filter(r => activeRule(r) && r.executor === executor);
  const deadline = deadlineOf(period, custom);
  return <Popover open={open} onOpenChange={setOpen}>
    <PopoverTrigger disabled={busy} className="inline-flex h-8 items-center gap-1 rounded-md px-2 text-xs hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"><CalendarClock className="size-3.5" />期限一括変更</PopoverTrigger>
    <PopoverContent align="end" className="w-72 gap-2">
      <AppSelect aria-label="一括変更するハーネス" value={executor} onValueChange={setExecutor}>
        <option value="">ハーネスを選択</option>
        {[...new Set(rules.filter(activeRule).map(r => r.executor))].map(id => <option value={id} key={id}>{providers.find(p => p.id === id)?.label ?? id}</option>)}
      </AppSelect>
      <DeadlineInput value={period} onChange={setPeriod} custom={custom} setCustom={setCustom} />
      <p className="text-xs text-muted-foreground">全用途の該当する{targets.length}件の期限のみ変更</p>
      <Button size="sm" disabled={busy || !targets.length || !deadline} onClick={() => { if (deadline) { onSave(targets.map(r => toItem(r, deadline))); setOpen(false); } }}>適用</Button>
    </PopoverContent>
  </Popover>;
}

export function TemporaryModelPriorityPanel({ ledger, providers, priorities, clearingPriorityId, onClearPriority, onClearPriorities, onCreatePriority, creatingPriority, standalone = false }: {
  ledger: LedgerEntry[]; providers: Provider[]; priorities: ModelPriorityRule[];
  clearingPriorityId?: string | null; onClearPriority?: (rule: ModelPriorityRule) => void;
  onClearPriorities?: (rules: ModelPriorityRule[]) => void;
  onCreatePriority?: (rules: PriorityCreateItem[]) => void; creatingPriority?: boolean; standalone?: boolean;
}) {
  const [filterUse, setFilterUse] = useState<PriorityUse | "all">(onCreatePriority ? "supervisor" : "all");
  const [query, setQuery] = useState("");
  const [providerFilter, setProviderFilter] = useState("");
  const [deadlineFilter, setDeadlineFilter] = useState("");
  const [filterTime, setFilterTime] = useState(0);
  useEffect(() => {
    if (!deadlineFilter || deadlineFilter === "reset") return;
    const timer = window.setInterval(() => setFilterTime(Date.now()), 60_000);
    return () => window.clearInterval(timer);
  }, [deadlineFilter]);
  const [copyUses, setCopyUses] = useState<Set<PriorityUse>>(new Set());
  const [adding, setAdding] = useState(false);
  const [showRoleDetails, setShowRoleDetails] = useState(false);
  const [target, setTarget] = useState("");
  const [newEffort, setNewEffort] = useState("");
  const [priorityDirection, setPriorityDirection] = useState<Direction>("prefer");
  const [priorityDays, setPriorityDays] = useState("7");
  const [custom, setCustom] = useState("");
  const [priorityUse, setPriorityUse] = useState<PriorityUse | "all">("supervisor");
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [drag, setDrag] = useState<string | null>(null);
  const [over, setOver] = useState<{id: string; after: boolean} | null>(null);
  const busy = Boolean(creatingPriority || clearingPriorityId);
  const availableRows = ledger.filter(entry => entry.enabled);
  const executorIds = [...new Set(availableRows.map(entry => entry.executor))];
  const addRows = filterUse === "all" ? availableRows : availableRows.filter(entry => !priorities.some(r => activeRule(r) && r.use === filterUse && r.ledger_id === entry.id));
  const selectedRows = addRows.filter(entry => target === `provider:${entry.executor}` || target === `model:${entry.id}`);
  const applicableUses = selectedRows.length ? priorityUses : [];
  const pairs = selectedRows.flatMap(entry => applicableUses.filter(use => priorityUse === "all" ? use !== "aux" : priorityUse === use).map(use => ({ ledger_id: entry.id, use })));
  const newOptions = selectedRows.length === 1 ? selectedRows[0].priority_effort_options ?? [] : [];
  function createItems(): PriorityCreateItem[] {
    const ranks = new Map<PriorityUse, number>();
    return pairs.map(pair => {
      const existing = priorities.find(r => keyOf(r) === keyOf(pair));
      const rank = existing?.rank ?? ranks.get(pair.use) ?? nextRank(priorities, pair.use);
      ranks.set(pair.use, Math.max(rank + 1, ranks.get(pair.use) ?? 0));
      return {...pair, direction: priorityDirection, ...deadline!, rank: priorityDirection === "prefer" ? rank : null, effort: priorityDirection === "prefer" && newOptions.includes(newEffort) ? newEffort : null};
    });
  }
  const deadline = deadlineOf(priorityDays, custom);
  const filtered = priorities.filter(rule => (filterUse === "all" || rule.use === filterUse)
    && (!providerFilter || rule.executor === providerFilter)
    && (!deadlineFilter || (deadlineFilter === "reset" ? rule.until_reset : !rule.until_reset && !!rule.expires_at && Date.parse(rule.expires_at) <= filterTime + Number(deadlineFilter) * 86400000))
    && `${rule.ledger_label} ${rule.executor} ${rule.use_label}`.toLowerCase().includes(query.trim().toLowerCase()));
  const selectedRules = priorities.filter(r => selected.has(r.id));
  const canClear = Boolean(onClearPriorities || onClearPriority);
  const canDrag = !!onCreatePriority && filterUse !== "all" && !busy;
  const roleRules = priorities.filter(r => activeRule(r) && r.use === filterUse);
  const rankedRules = roleRules.filter(rankedRule).sort(sortRank);
  const autoRules = roleRules.filter(r => r.direction === "prefer" && r.rank == null).sort(sortRank);
  const avoidRules = roleRules.filter(r => r.direction === "avoid").sort(sortRank);
  function selectRole(use: PriorityUse | "all") {
    setFilterUse(use); setPriorityUse(use); setSelected(new Set()); setAdding(false);
    setShowRoleDetails(false); setQuery(""); setProviderFilter(""); setDeadlineFilter("");
    setTarget(""); setNewEffort(""); setPriorityDirection("prefer"); setCopyUses(new Set());
  }
  function startAdd(direction: Direction = "prefer") {
    setAdding(v => priorityDirection === direction ? !v : true); setPriorityUse(filterUse); setPriorityDirection(direction);
    setTarget(""); setNewEffort("");
  }
  function clear(rules: ModelPriorityRule[]) {
    if (onClearPriorities) onClearPriorities(rules);
    else if (rules.length === 1) onClearPriority?.(rules[0]);
    setSelected(new Set());
  }
  function toggle(rules: ModelPriorityRule[]) {
    setSelected(prev => {
      const next = new Set(prev), remove = rules.every(rule => next.has(rule.id));
      rules.forEach(rule => remove ? next.delete(rule.id) : next.add(rule.id));
      return next;
    });
  }
  function move(id: string, targetId: string | null, direction: Direction, after = false) {
    if (!canDrag) return;
    const rule = priorities.find(r => r.id === id);
    if (!rule || rule.use !== filterUse || id === targetId) return;
    const ordered = rankedRules.filter(r => r.id !== id);
    if (direction === "prefer") {
      const index = targetId ? ordered.findIndex(r => r.id === targetId) : ordered.length;
      ordered.splice(index < 0 ? ordered.length : index + Number(after), 0, { ...rule, direction: "prefer" });
    }
    const updates = ordered.map((r, i) => orderItem(r, i + 1));
    if (direction === "avoid") updates.push(orderItem(rule, null, "avoid"));
    if (updates.length) onCreatePriority?.(updates);
  }
  const sourceRanks = rankedRules;
  const copyChoices = sourceRanks.length ? priorityUses.filter(use => use !== filterUse) : [];
  function copyOrder() {
    const updates: PriorityCreateItem[] = [];
    for (const use of copyChoices.filter(u => copyUses.has(u))) {
      const existing = priorities.filter(r => activeRule(r) && r.use === use);
      const sourceIds = new Set(sourceRanks.map(r => r.ledger_id));
      let rank = 0;
      for (const source of sourceRanks) {
        const targetRule = existing.find(r => r.ledger_id === source.ledger_id);
        // Copy only positive preferences. Never override an explicit avoidance.
        if (targetRule?.direction === "avoid") continue;
        if (targetRule) updates.push(orderItem(targetRule, ++rank));
        else if (availableRows.some(row => row.id === source.ledger_id)) {
          updates.push({ledger_id: source.ledger_id, use, direction: "prefer", rank: ++rank, effort: source.effort, expires_at: source.expires_at, until_reset: source.until_reset, reason: source.reason});
        }
      }
      for (const rule of existing.filter(rankedRule).sort(sortRank)) {
        if (!sourceIds.has(rule.ledger_id)) updates.push(orderItem(rule, ++rank));
      }
    }
    if (updates.length) onCreatePriority?.(updates);
    setCopyUses(new Set());
  }
  function moveKeyboard(rule: ModelPriorityRule, delta: number) {
    const ordered = priorities.filter(r => r.use === rule.use && rankedRule(r)).sort(sortRank);
    const from = ordered.findIndex(r => r.id === rule.id), to = from + delta;
    if (from < 0 || to < 0 || to >= ordered.length || busy) return;
    ordered.splice(from, 1); ordered.splice(to, 0, rule);
    onCreatePriority?.(ordered.map((r, i) => orderItem(r, i + 1)));
  }
  function drop(event: React.DragEvent, targetId: string | null, direction: Direction) {
    event.preventDefault(); event.stopPropagation();
    const id = drag || event.dataTransfer.getData("text/plain");
    const rect = event.currentTarget.getBoundingClientRect();
    const after = event.clientY > rect.top + rect.height / 2;
    setDrag(null); setOver(null);
    if (id) move(id, targetId, direction, after);
  }
  function groups(direction: Direction) {
    const items = filtered.filter(r => r.direction === direction).sort(sortRank);
    const map = new Map<string, ModelPriorityRule[]>();
    for (const r of items) {
      const key = filterUse === "all" ? `${r.ledger_id}|${r.expires_at}|${r.until_reset}` : r.id;
      const group = map.get(key) ?? []; group.push(r); map.set(key, group);
    }
    const result = [...map.values()];
    return filterUse === "all" ? result.sort((a, b) => a[0].ledger_label.localeCompare(b[0].ledger_label, "ja")) : result;
  }
  if (!onCreatePriority && !priorities.length) return null;
  return <section className="min-w-0 space-y-2 text-sm" aria-label="期間限定の優先">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2">
        {standalone ? <h2 className="text-lg font-semibold tracking-tight">期間限定優先設定</h2> : <h3 className="font-semibold">一時優先順位</h3>}
        {standalone && <span className="text-xs tabular-nums text-muted-foreground">{priorities.length}件</span>}
        <HelpPopover label="期間限定の優先"><p>性能点は変更しません。期限後は通常の選択に戻ります。用途を選ぶと並べ替えできます。通常候補を期限内だけ優先します。利用不可・枠切れのモデルはスキップします。接続状態・利用枠の表示は取得時点の情報です。</p></HelpPopover>
      </div>
      {onCreatePriority && <Button size="sm" onClick={() => startAdd()} variant={adding ? "secondary" : "default"} disabled={busy}><Plus className="size-4" />追加</Button>}
    </div>
    <div role="group" aria-label="優先順位の用途" className="flex flex-wrap gap-1 border-b border-border pb-2">
      {priorityUses.map(use => <Button key={use} size="sm" variant={filterUse === use ? "secondary" : "ghost"} aria-pressed={filterUse === use} className={filterUse === use ? "border border-primary/40 font-medium text-primary" : "text-muted-foreground"} onClick={() => selectRole(use)} disabled={busy}>{priorityLabels[use]}</Button>)}
      <Button size="sm" variant={filterUse === "all" ? "secondary" : "ghost"} aria-pressed={filterUse === "all"} onClick={() => selectRole("all")} disabled={busy}>全設定・詳細</Button>
    </div>
    {filterUse !== "all" && <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-baseline gap-2"><h4 className="font-semibold">{priorityLabels[filterUse]}</h4><span className="text-xs text-muted-foreground">{rankedRules.length}モデル</span></div>
      <div className="flex flex-wrap items-center gap-1">
        {onCreatePriority && rankedRules.length > 0 && <Popover onOpenChange={open => {if (open) setCopyUses(new Set());}}>
          <PopoverTrigger disabled={busy} className="inline-flex h-8 items-center gap-1 rounded-md px-2 text-xs hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring"><Copy className="size-3.5" />別用途にコピー</PopoverTrigger>
          <PopoverContent align="end" className="w-72 gap-2">
            <p className="text-xs text-muted-foreground">未登録モデルを追加し、共通候補の順番をコピーします。既存の期限・Effortと回避設定は維持します。</p>
            <div className="max-h-56 space-y-1 overflow-y-auto">{copyChoices.map(use => <label key={use} className="flex items-center gap-2 text-sm"><Checkbox className="border-muted-foreground" checked={copyUses.has(use)} onCheckedChange={checked => setCopyUses(prev => {const next = new Set(prev); if(checked) next.add(use); else next.delete(use); return next;})} />{priorityLabels[use]}</label>)}</div>
            <Button size="sm" disabled={!copyUses.size || busy} onClick={copyOrder}>順位をコピー</Button>
          </PopoverContent>
        </Popover>}
        {onCreatePriority && <BulkDeadline rules={priorities} providers={providers} busy={busy} onSave={onCreatePriority} />}
      </div>
    </div>}
    {adding && <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/20 p-2">
      <AppSelect className="max-w-full" aria-label="優先対象" value={target} onValueChange={value => { setTarget(value); setPriorityUse(filterUse); setNewEffort(""); }}>
        <option value="">対象を選択</option>
        {filterUse === "all" && <optgroup label="ハーネス単位">{executorIds.map(id => <option key={id} value={`provider:${id}`}>{providers.find(p => p.id === id)?.label ?? id}（全モデル）</option>)}</optgroup>}
        <optgroup label="モデル単位">{addRows.map(entry => <option key={entry.id} value={`model:${entry.id}`}>{entry.label}</option>)}</optgroup>
      </AppSelect>
      {filterUse === "all" && <><AppSelect aria-label="対象用途" value={priorityUse} onValueChange={value => setPriorityUse(value as PriorityUse | "all")}>
        <option value="all">全役割（窓口・補助を除く）</option>{applicableUses.map(use => <option key={use} value={use}>{priorityLabels[use]}</option>)}
      </AppSelect>
      <AppSelect aria-label="一時的な優先方向" value={priorityDirection} onValueChange={v => setPriorityDirection(v as Direction)}><option value="prefer">優先</option><option value="avoid">回避</option></AppSelect></>}
      {filterUse !== "all" && <span className="text-xs text-muted-foreground">{priorityDirection === "prefer" ? "優先候補を追加" : "回避候補を追加"}</span>}
      {priorityDirection === "prefer" && newOptions.length > 0 && <AppSelect aria-label="推論レベル" value={newEffort} onValueChange={setNewEffort}><option value="">既定のEffort</option>{newOptions.map(level => <option key={level} value={level}>{level}</option>)}</AppSelect>}
      <DeadlineInput value={priorityDays} onChange={setPriorityDays} custom={custom} setCustom={setCustom} />
      <Button size="sm" disabled={busy || !pairs.length || !deadline} onClick={() => { if (deadline) { onCreatePriority?.(createItems()); setAdding(false); } }}>適用{pairs.length > 0 ? ` (${pairs.length})` : ""}</Button>
      <Button variant="ghost" size="icon-sm" aria-label="追加をキャンセル" onClick={() => setAdding(false)}><X /></Button>
      {!deadline && <p role="alert" className="text-xs text-destructive">現在から31日以内の期限を指定してください。</p>}
    </div>}
    {standalone && !priorities.length && <p data-testid="priority-empty" className="border-y border-border-subtle py-3 text-xs text-muted-foreground">期間限定の優先はありません。「追加」で、期限付きで特定のモデルを優先・回避できます。</p>}
    {filterUse !== "all" && <>
      <div className="space-y-1.5" data-testid="ranked-priority-list" onDragOver={e => { if (canDrag) e.preventDefault(); }} onDrop={e => drop(e, null, "prefer")}>
        {rankedRules.map((rule, index) => {
          const entry = ledger.find(row => row.id === rule.ledger_id);
          const provider = providers.find(row => row.id === rule.executor);
          const status = routeStatus(entry, provider);
          const options = entry?.priority_effort_options ?? [];
          const defaultEffort = entry?.route.kind === "llm" ? entry.route.effort : null;
          const paid = entry?.route.kind === "llm" && entry.route.billing === "paid";
          return <div key={rule.id} data-testid={"ranked-priority-" + rule.id}
            className={"flex min-w-0 flex-wrap items-center gap-2 rounded-lg border border-border bg-card px-2 py-2 sm:flex-nowrap " + (over?.id === rule.id ? (over.after ? "shadow-[inset_0_-2px_0_var(--primary)]" : "shadow-[inset_0_2px_0_var(--primary)]") : "") + (drag === rule.id ? " opacity-50" : "")}
            onDragOver={e => { if (canDrag) { e.preventDefault(); e.stopPropagation(); const rect=e.currentTarget.getBoundingClientRect(); setOver({id:rule.id,after:e.clientY > rect.top + rect.height/2}); } }}
            onDragLeave={() => setOver(current => current?.id === rule.id ? null : current)} onDrop={e => drop(e,rule.id,"prefer")}>
            {canDrag && <button type="button" draggable aria-label={rule.ledger_label+"を並べ替え"} title="ドラッグ、または上下キーで並べ替え" className="cursor-grab rounded p-1 text-muted-foreground hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring" onDragStart={e => { e.dataTransfer.setData("text/plain",rule.id); e.dataTransfer.effectAllowed="move"; setDrag(rule.id); }} onDragEnd={() => { setDrag(null); setOver(null); }} onKeyDown={e => { if(e.key === "ArrowUp" || e.key === "ArrowDown") {e.preventDefault(); moveKeyboard(rule,e.key === "ArrowUp"?-1:1);} }}><GripVertical className="size-4"/></button>}
            <span className="w-5 shrink-0 text-center text-base font-semibold tabular-nums text-muted-foreground">{index+1}</span>
            <div className="min-w-28 flex-1">
              <RuleEdit rules={[rule]} ledger={ledger} all={priorities} busy={busy} onSave={onCreatePriority} label={rule.ledger_label+"を編集"} trigger={<span className="block font-medium break-words">{rule.ledger_label}</span>}/>
              <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground"><span className={status === "接続可" ? "text-foreground/75" : status === "枠切れ" ? "text-destructive" : ""}>{status}</span>{paid && <span>課金可</span>}</div>
            </div>
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              {options.length && onCreatePriority ? <AppSelect size="sm" className="w-24" aria-label={rule.ledger_label+"のEffort"} disabled={busy || !entry?.enabled} value={rule.effort ?? ""} onValueChange={effort => onCreatePriority([toItem(rule,{effort:effort || null})])}><option value="">{defaultEffort ? "既定: "+defaultEffort : "既定"}</option>{options.map(level => <option key={level} value={level}>{level}</option>)}</AppSelect> : <span className="px-1 text-xs text-muted-foreground">{rule.effort ?? defaultEffort ?? "固定"}</span>}
              <RuleEdit rules={[rule]} ledger={ledger} all={priorities} busy={busy} onSave={onCreatePriority} deadlineOnly label={rule.ledger_label+"の期限を変更"} trigger={<span className="inline-flex items-center gap-1 whitespace-nowrap text-xs tabular-nums"><CalendarClock className="size-3.5 text-muted-foreground"/>{formatPriorityDeadline(rule)}</span>}/>
            </div>
            {onCreatePriority && <div className="ml-auto flex shrink-0 items-center gap-0.5">
              <Button size="icon-xs" variant="ghost" aria-label={rule.ledger_label+"を上へ"} disabled={busy||index===0} onClick={()=>moveKeyboard(rule,-1)}><ChevronUp className="size-4"/></Button>
              <Button size="icon-xs" variant="ghost" aria-label={rule.ledger_label+"を下へ"} disabled={busy||index===rankedRules.length-1} onClick={()=>moveKeyboard(rule,1)}><ChevronDown className="size-4"/></Button>
            </div>}
            {canClear && <Button size="icon-xs" variant="ghost" disabled={busy} aria-label={rule.ledger_label+"の優先を解除"} onClick={()=>clear([rule])}><X className="size-3.5"/></Button>}
          </div>;
        })}
      </div>
      <div className="flex items-center gap-2 rounded-lg border border-dashed border-border bg-muted/20 px-3 py-2.5">
        <Workflow className="size-4 shrink-0 text-muted-foreground"/><div><div className="text-sm font-medium">通常の自動モデル選択</div><div className="text-xs text-muted-foreground">{rankedRules.length ? "上記候補がすべて利用不可の場合" : "一時優先順位の指定なし"}</div></div>
      </div>
      <div className="border-t border-border pt-1.5">
        <button type="button" aria-expanded={showRoleDetails} className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-xs text-muted-foreground hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring" onClick={()=>setShowRoleDetails(v=>!v)}><ChevronDown className={"size-3.5 "+(showRoleDetails?"rotate-180":"")}/>詳細設定<span className="ml-auto">順位未指定 {autoRules.length}・回避 {avoidRules.length}</span></button>
        {showRoleDetails && <div className="space-y-2 px-1">
          {([["順位未指定",autoRules],["回避",avoidRules]] as const).map(([label,rules])=><div key={label} className="space-y-1">
            <div className="flex items-center justify-between text-xs font-medium">{label}{label==="回避" && onCreatePriority && <Button size="xs" variant="ghost" disabled={busy} onClick={()=>startAdd("avoid")}>＋ 回避を追加</Button>}</div>
            {rules.map(rule=><div key={rule.id} className="flex min-w-0 flex-wrap items-center gap-2 border-b border-border py-1.5 text-xs">
              <div className="min-w-0 flex-1"><RuleEdit rules={[rule]} ledger={ledger} all={priorities} busy={busy} onSave={onCreatePriority} label={rule.ledger_label+"を編集"} trigger={<span className="font-medium">{rule.ledger_label}</span>}/></div>
              <RuleEdit rules={[rule]} ledger={ledger} all={priorities} busy={busy} onSave={onCreatePriority} deadlineOnly label={rule.ledger_label+"の期限を変更"} trigger={<span>{formatPriorityDeadline(rule)}</span>}/>
              {onCreatePriority && <Button size="xs" variant="outline" disabled={busy} onClick={()=>onCreatePriority([orderItem(rule,nextRank(priorities,rule.use),"prefer")])}>優先に追加</Button>}
              {canClear && <Button size="icon-xs" variant="ghost" disabled={busy} aria-label={rule.ledger_label+"の設定を解除"} onClick={()=>clear([rule])}><X className="size-3.5"/></Button>}
            </div>)}
            {!rules.length && <p className="py-1 text-xs text-muted-foreground">設定なし</p>}
          </div>)}
        </div>}
      </div>
    </>}
    {filterUse === "all" && (!standalone || priorities.length > 0) && <>
    <div className="flex flex-wrap items-center gap-2">
      <AppSelect aria-label="表示用途" value={filterUse} onValueChange={v => selectRole(v as PriorityUse | "all")}>
        <option value="all">全用途</option>{priorityUses.map(use => <option key={use} value={use}>{priorityLabels[use]}</option>)}
      </AppSelect>
      <label className="relative min-w-28 flex-1 max-w-64"><Search className="pointer-events-none absolute top-2 left-2 size-4 text-muted-foreground" /><input aria-label="モデルを検索" placeholder="モデルを検索…" className={control + " w-full pl-8"} value={query} onChange={e => setQuery(e.target.value)} /></label>
      <Popover>
        <PopoverTrigger aria-label="プロバイダー・期限で絞り込む" className={"inline-flex h-8 items-center gap-1 rounded-md px-2 hover:bg-muted focus-visible:ring-2 focus-visible:ring-ring " + (providerFilter || deadlineFilter ? "text-primary" : "text-muted-foreground")}><ListFilter className="size-4" /><span className="text-xs">絞り込み</span>{(providerFilter || deadlineFilter) && <span className="size-1.5 rounded-full bg-primary" />}</PopoverTrigger>
        <PopoverContent align="end" className="w-64">
          <AppSelect aria-label="プロバイダー" value={providerFilter} onValueChange={setProviderFilter}><option value="">全プロバイダー</option>{[...new Set(priorities.map(r => r.executor))].map(id => <option key={id} value={id}>{providers.find(p => p.id === id)?.label ?? id}</option>)}</AppSelect>
          <AppSelect aria-label="期限で絞り込み" value={deadlineFilter} onValueChange={value => { setFilterTime(Date.now()); setDeadlineFilter(value); }}><option value="">すべての期限</option><option value="1">24時間以内</option><option value="7">7日以内</option><option value="reset">週次リセットまで</option></AppSelect>
          <Button size="sm" variant="ghost" onClick={() => {setProviderFilter(""); setDeadlineFilter("");}}>絞り込みを解除</Button>
        </PopoverContent>
      </Popover>
      {selectedRules.length > 0 && <div className="ml-auto flex items-center gap-2">
        <span className="text-xs">{selectedRules.length}件選択</span>
        <RuleEdit rules={selectedRules} ledger={ledger} all={priorities} busy={busy} onSave={onCreatePriority} label="選択した設定を編集" trigger={<span className="inline-flex items-center gap-1"><Pencil className="size-3.5" />編集</span>} />
        {onClearPriorities && <Button size="xs" variant="ghost" disabled={busy} onClick={() => clear(selectedRules)}>解除</Button>}
        <Button size="icon-xs" variant="ghost" aria-label="選択を解除" onClick={() => setSelected(new Set())}><X /></Button>
      </div>}
    </div>
    {(["prefer", "avoid"] as const).map(direction => {
      const grouped = groups(direction);
      return <div key={direction} className="min-w-0 overflow-x-auto rounded-md border border-border">
        <table className="w-full min-w-[440px] table-fixed text-left">
          <caption className="border-b border-border bg-muted/35 px-2 py-1.5 text-left text-xs font-medium">{direction === "prefer" ? "優先" : "回避"}<span className="ml-1 text-muted-foreground tabular-nums">{grouped.reduce((n,g)=>n+g.length,0)}</span></caption>
          <colgroup><col className="w-8"/><col/><col className="w-[28%]"/><col className="w-[24%]"/><col className="w-8"/></colgroup>
          <thead className="border-b border-border text-xs text-muted-foreground"><tr>
            <th className="px-2 py-1.5"><Checkbox className="border-muted-foreground" aria-label={(direction==="prefer"?"優先":"回避")+"の表示行を選択"} checked={grouped.length>0&&grouped.every(g=>g.every(r=>selected.has(r.id)))} disabled={!grouped.length} onCheckedChange={()=>toggle(grouped.flat())}/></th>
            <th className="px-1 font-normal">モデル</th><th className="px-1 font-normal">用途</th><th className="px-1 font-normal">有効期限</th><th><span className="sr-only">解除</span></th>
          </tr></thead>
          <tbody>{grouped.map(group=>{
            const rule=group[0];
            const entry=ledger.find(row=>row.id===rule.ledger_id);
            const status=routeStatus(entry,providers.find(p=>p.id===rule.executor));
            const effortSet=new Set(group.map(r=>r.effort??""));
            return <tr key={rule.id} className="h-10 border-b border-border last:border-b-0 hover:bg-muted/30">
              <td className="px-2"><Checkbox className="border-muted-foreground" aria-label={rule.ledger_label+" "+group.map(r=>r.use_label).join("・")+"を選択"} checked={group.every(r=>selected.has(r.id))} onCheckedChange={()=>toggle(group)}/></td>
              <td className="min-w-0 px-1 py-1">
                <RuleEdit rules={group} ledger={ledger} all={priorities} busy={busy} onSave={onCreatePriority} label={rule.ledger_label+"を編集"} trigger={<span className="block truncate font-medium" title={rule.ledger_label}>{rule.ledger_label}{effortSet.size===1&&rule.effort?" · "+rule.effort:effortSet.size>1?" · 複数Effort":""}</span>}/>
                <span className="block text-[11px] text-muted-foreground">{status}{entry?.route.kind==="llm"&&entry.route.billing==="paid"?" · 課金可":""}</span>
              </td>
              <td className="px-1 py-1"><div className="flex flex-wrap gap-1">{group.map(r=><RuleEdit key={r.id} rules={[r]} ledger={ledger} all={priorities} busy={busy} onSave={onCreatePriority} label={r.ledger_label+"の"+r.use_label+"を編集"} trigger={<span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground whitespace-nowrap">{r.use_label}</span>}/>)}</div></td>
              <td className="px-1 text-xs tabular-nums"><RuleEdit rules={group} ledger={ledger} all={priorities} busy={busy} onSave={onCreatePriority} deadlineOnly label={rule.ledger_label+"の期限を変更"} trigger={<span className="block truncate" title={formatPriorityDeadline(rule)}>{formatPriorityDeadline(rule)}</span>}/></td>
              <td>{canClear&&(onClearPriorities||group.length===1)&&<Button variant="ghost" size="icon-xs" disabled={busy} aria-label={rule.ledger_label+"（"+group.map(r=>r.use_label).join("・")+"）の優先指示を解除"} onClick={()=>clear(group)}><X className="size-3.5"/></Button>}</td>
            </tr>;
          })}{!grouped.length&&<tr><td colSpan={5} className="px-3 py-3 text-center text-xs text-muted-foreground">{query?"一致する設定なし":"設定なし"}</td></tr>}</tbody>
        </table>
      </div>;
    })}
    </>}
  </section>;
}
