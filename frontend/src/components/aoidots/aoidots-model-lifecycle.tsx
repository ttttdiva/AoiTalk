"use client";

import { useMemo, useRef, useState } from "react";
import { Search, RefreshCw, X, History, Pencil, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { AppSelect } from "@/components/ui/app-select";
import { HelpPopover } from "@/components/ui/help-popover";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from "@/components/ui/dialog";
import { SettingsSectionHeader } from "./aoidots-settings-parts";
import { ModelBenchmarkHistory } from "@/components/settings/agent-map/model-benchmark-history";
import type { Team, LifecycleHistoryItem, LifecycleMeasurement, LifecycleRecord, LifecycleRow, LifecycleStatus, ModelLifecycleView } from "@/components/settings/agent-map/agent-map-model";

/** Resolves true when saved; otherwise false or the server's reason, shown inside the editor. */
export type LifecycleSave = (modelId: string, record: LifecycleRecord, expectedUpdatedAt: string | null) => Promise<boolean | string>;

const STATUS_ORDER: LifecycleStatus[] = ["adopted", "testing", "reserve", "rejected", "deleted", "unknown"];
const FALLBACK_STATUS: Record<LifecycleStatus, string> = { adopted: "採用中", testing: "検証中", reserve: "予備", rejected: "不採用", deleted: "削除済み", unknown: "不明" };
const STATUS_TONE: Record<LifecycleStatus, string> = {
  adopted: "border-success/40 text-success",
  testing: "border-info/40 text-info",
  reserve: "border-border text-foreground",
  rejected: "border-destructive/40 text-destructive",
  deleted: "border-border text-muted-foreground line-through decoration-1",
  unknown: "border-dashed border-border text-muted-foreground",
};
const KIND_LABEL: Record<LifecycleMeasurement["kind"], string> = { measured: "実測", reported: "申告・過去記録" };
const emptyRecord = (row: LifecycleRow): LifecycleRecord => ({ label: "", tags: [], usage: "", status: row.effective_status, reason: "", introduced_on: null, last_evaluated_on: null, measurements: [] });
const statusLabel = (view: ModelLifecycleView | undefined, status: LifecycleStatus) => view?.statuses.find(item => item.id === status)?.label ?? FALLBACK_STATUS[status];

export function LifecycleStatusBadge({ status, label }: { status: LifecycleStatus; label: string }) {
  return <span data-lifecycle-status={status} className={"inline-flex h-5 shrink-0 items-center rounded-[5px] border px-1.5 text-[11px] font-medium leading-none " + STATUS_TONE[status]}>{label}</span>;
}

function matches(row: LifecycleRow, query: string) {
  const record = row.record;
  return [row.label, row.id, row.executor, row.model, record?.usage, record?.reason, ...(record?.tags ?? []), ...row.active_uses]
    .filter(Boolean).join(" ").toLowerCase().includes(query.trim().toLowerCase());
}

function MeasurementSummary({ item }: { item: LifecycleMeasurement }) {
  return <div className="min-w-0 space-y-0.5">
    <p className="whitespace-pre-line [overflow-wrap:anywhere]"><span className="mr-1 text-[11px] text-muted-foreground">{KIND_LABEL[item.kind]}{item.measured_on ? " · " + item.measured_on : ""}</span>{item.metrics}</p>
    {item.conditions && <p className="whitespace-pre-line text-[11px] text-muted-foreground [overflow-wrap:anywhere]">条件: {item.conditions}</p>}
    {item.source && <p className="text-[11px] text-muted-foreground [overflow-wrap:anywhere]">根拠: {item.source}</p>}
  </div>;
}

export function LifecycleSettings({ team, busy, onSaveLifecycle, onRefresh }: {
  team: Team; busy: boolean; onSaveLifecycle: LifecycleSave; onRefresh: () => void;
}) {
  const [query, setQuery] = useState("");
  const [executor, setExecutor] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const executors = [...new Set((team.model_lifecycle?.rows ?? []).map(row => row.executor).filter(Boolean))].sort();
  return <>
    <SettingsSectionHeader title="モデル管理" actions={<Button size="sm" variant="ghost" disabled={busy} onClick={onRefresh}><RefreshCw className="size-3.5" />再取得</Button>} />
    <div className="flex flex-wrap items-center gap-2 border-y border-border-subtle py-2">
      <div className="relative min-w-40 flex-1 basis-40 sm:max-w-xs"><Search aria-hidden="true" className="pointer-events-none absolute left-2 top-2 size-3.5 text-muted-foreground" /><Input ref={searchRef} className="h-8 pl-7 pr-7" value={query} onChange={event => { setQuery(event.target.value); }} placeholder="モデル・経路を検索" aria-label="モデルを絞り込み" />{query && <button type="button" aria-label="検索をクリア" onClick={() => { setQuery(""); searchRef.current?.focus(); }} className="absolute right-2 top-2 text-muted-foreground hover:text-foreground"><X className="size-4" /></button>}</div>
      <AppSelect aria-label="実行経路で絞り込み" value={executor} onValueChange={value => { setExecutor(value); }}><option value="">全経路</option>{executors.map(id => <option key={id} value={id}>{id}</option>)}</AppSelect>
    </div>
    <AoiDotsModelLifecycle view={team.model_lifecycle} query={query} executor={executor} busy={busy} onSave={onSaveLifecycle} />
  </>;
}

export function AoiDotsModelLifecycle({ view, query, executor, busy, onSave }: {
  view: ModelLifecycleView | undefined; query: string; executor: string; busy: boolean; onSave: LifecycleSave;
}) {
  const [status, setStatus] = useState<"" | LifecycleStatus | "recorded">("");
  const [editing, setEditing] = useState<LifecycleRow | null>(null);
  const [history, setHistory] = useState<LifecycleRow | null>(null);
  const rows = useMemo(() => (view?.rows ?? [])
    .filter(row => (!executor || row.executor === executor) && matches(row, query)
      && (!status || (status === "recorded" ? row.record !== null : row.effective_status === status)))
    .sort((a, b) => Number(a.record === null) - Number(b.record === null)
      || STATUS_ORDER.indexOf(a.effective_status) - STATUS_ORDER.indexOf(b.effective_status)
      || a.label.localeCompare(b.label, "ja")), [view, executor, query, status]);
  if (!view) return <p className="text-xs text-muted-foreground">このサーバーはモデル管理情報に未対応です。</p>;
  const recorded = view.rows.filter(row => row.record).length;
  return <div className="space-y-2">
    <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
      <span className="tabular-nums"><strong className="font-semibold text-foreground">{recorded}</strong> 件記録済み · {view.rows.length - recorded} 件未記録</span>
      <HelpPopover label="モデル管理情報について">
        <p>用途・採否・実測を持ち主が記録する欄です。経路の選出やスコアには影響しません。更新すると以前の内容は履歴に残り、モデルを削除・置換した後も記録は保持されます。</p>
        <p>「利用中」はサーバー設定から確認できる事実（ローカル既定・Jobローカル経路・判定モデル）です。記録が無い状態は「不明」と表示します。</p>
      </HelpPopover>
      {rows.length !== view.rows.length && <span className="tabular-nums" role="status">{rows.length} / {view.rows.length} 件</span>}
      <AppSelect aria-label="採否の状態で絞り込み" value={status} onValueChange={value => setStatus(value as typeof status)} className="ml-auto">
        <option value="">全状態</option><option value="recorded">記録済みのみ</option>
        {STATUS_ORDER.map(id => <option key={id} value={id}>{statusLabel(view, id)}</option>)}
      </AppSelect>
    </div>
    <div className="max-h-[calc(100dvh-15rem)] overflow-auto rounded-[8px] border border-border-subtle focus-visible:outline-2 focus-visible:outline-ring" tabIndex={0} aria-label="モデル管理情報の一覧（スクロールできます）">
      {/* 理由と実測は長文になるため、各モデルの2段目に表の全幅で出す。 */}
      <table className="w-full min-w-[38rem] table-fixed border-separate border-spacing-0 text-left text-xs">
        <colgroup><col className="w-44 sm:w-52" /><col className="w-20" /><col /><col className="w-28" /><col className="w-20" /></colgroup>
        <thead className="sticky top-0 z-20 bg-card"><tr className="text-muted-foreground">
          <th scope="col" className="sticky left-0 z-30 border-b border-border bg-card px-2.5 py-2 font-medium">モデル</th>
          <th scope="col" className="border-b border-border px-2 py-2 font-medium">状態</th>
          <th scope="col" className="border-b border-border px-2 py-2 font-medium">用途</th>
          <th scope="col" className="border-b border-border px-2 py-2 font-medium">導入 / 評価</th>
          <th scope="col" className="border-b border-border px-2 py-2 font-medium"><span className="sr-only">操作</span></th>
        </tr></thead>
        {rows.map(row => {
          const record = row.record;
          const latest = record?.measurements[0];
          const name = record?.label || row.label;
          return <tbody key={row.id} data-testid="lifecycle-row" data-model-id={row.id} className="align-top [&:hover_td]:bg-muted/30 [&:hover_th]:bg-muted/30">
            <tr>
              <th scope="row" rowSpan={2} className="sticky left-0 z-10 border-b border-border-subtle/60 bg-card px-2.5 py-2 font-normal">
                <span className="block text-[13px] font-medium leading-4 [overflow-wrap:anywhere]">{name}</span>
                {row.source === "ledger" && <ModelBenchmarkHistory ledgerId={row.id} label={name} />}
                <span className="block text-[11px] leading-4 text-muted-foreground [overflow-wrap:anywhere]">{row.model || row.id}{row.executor ? " · " + row.executor : ""}</span>
                {row.active_uses.length > 0 && <span className="mt-1 flex flex-wrap gap-1">{row.active_uses.map(use => <span key={use} className="rounded-[4px] bg-muted px-1 text-[11px] text-foreground">利用中: {use}</span>)}</span>}
              </th>
              <td className="px-2 pt-2"><LifecycleStatusBadge status={row.effective_status} label={statusLabel(view, row.effective_status)} />{!record && row.source === "retired" && <span className="mt-1 block text-[11px] text-muted-foreground">コード上で廃止</span>}</td>
              <td className="px-2 pt-2">
                {record?.tags.length ? <span className="flex flex-wrap gap-1">{record.tags.map(tag => <span key={tag} className="rounded-[4px] border border-border-subtle px-1 text-[11px]">{tag}</span>)}</span> : null}
                {record?.usage ? <span className="mt-1 block [overflow-wrap:anywhere]">{record.usage}</span> : !record?.tags.length && <span className="text-muted-foreground">未記録</span>}
              </td>
              <td className="px-2 pt-2 tabular-nums">
                <span className="block"><span className="text-muted-foreground">導入 </span>{record?.introduced_on ?? "—"}</span>
                <span className="block"><span className="text-muted-foreground">評価 </span>{record?.last_evaluated_on ?? "—"}</span>
              </td>
              <td rowSpan={2} className="border-b border-border-subtle/60 px-1 py-1.5">
                <div className="flex flex-col items-end gap-0.5">
                  <Button size="sm" variant="ghost" disabled={busy} aria-label={name + "の管理情報を編集"} onClick={() => setEditing(row)}><Pencil className="size-3.5" />編集</Button>
                  {row.history_count > 0 && <Button size="sm" variant="ghost" aria-label={name + "の変更履歴"} onClick={() => setHistory(row)}><History className="size-3.5" />{row.history_count}</Button>}
                </div>
              </td>
            </tr>
            <tr>
              <td colSpan={3} className="border-b border-border-subtle/60 px-2 pb-2 pt-1">
                <p className="[overflow-wrap:anywhere]"><span className="mr-1 text-[11px] text-muted-foreground">採否理由</span>{record?.reason || <span className="text-muted-foreground">{row.default_reason || "未記録"}</span>}</p>
                {latest && <div className="mt-1 border-l-2 border-border-subtle pl-2"><MeasurementSummary item={latest} />{record.measurements.length > 1 && <span className="text-[11px] text-muted-foreground">ほか {record.measurements.length - 1} 件（編集で表示）</span>}</div>}
              </td>
            </tr>
          </tbody>;
        })}
      </table>
      {!rows.length && <p className="p-4 text-muted-foreground">該当するモデルがありません。</p>}
    </div>
    {editing && <LifecycleEditor row={editing} view={view} busy={busy} onClose={() => setEditing(null)} onSave={onSave} />}
    {history && <LifecycleHistory row={history} view={view} onClose={() => setHistory(null)} />}
  </div>;
}

function LifecycleEditor({ row, view, busy, onClose, onSave }: { row: LifecycleRow; view: ModelLifecycleView; busy: boolean; onClose: () => void; onSave: LifecycleSave }) {
  const initial = row.record ?? emptyRecord(row);
  const [draft, setDraft] = useState<LifecycleRecord>({ ...initial, measurements: initial.measurements.map(item => ({ ...item })) });
  const [tags, setTags] = useState(initial.tags.join(", "));
  const [failed, setFailed] = useState<string | null>(null);
  const set = <K extends keyof LifecycleRecord>(key: K, value: LifecycleRecord[K]) => { setFailed(null); setDraft(current => ({ ...current, [key]: value })); };
  const setMeasurement = (index: number, patch: Partial<LifecycleMeasurement>) => set("measurements", draft.measurements.map((item, i) => i === index ? { ...item, ...patch } : item));
  const parsedTags = [...new Set(tags.split(/[,、]/).map(tag => tag.trim()).filter(Boolean))];
  const invalid = parsedTags.length > 8 || parsedTags.some(tag => tag.length > 24) || draft.usage.length > 200 || draft.reason.length > 300 || draft.measurements.some(item => !item.metrics.trim());
  async function save() {
    // Send only the editable fields; server-owned values such as updated_at are rejected.
    const record: LifecycleRecord = {
      label: draft.label, tags: parsedTags, usage: draft.usage, status: draft.status, reason: draft.reason,
      introduced_on: draft.introduced_on || null, last_evaluated_on: draft.last_evaluated_on || null,
      measurements: draft.measurements.map(({ kind, measured_on, metrics, conditions, source }) => ({ kind, measured_on: measured_on || null, metrics, conditions, source })),
    };
    const result = await onSave(row.id, record, row.record?.updated_at ?? null);
    if (result === true) onClose();
    else setFailed(typeof result === "string" && result ? result : "");
  }
  const name = row.record?.label || row.label;
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
    <DialogContent size="2xl" className="max-h-[calc(100dvh-2rem)] overflow-y-auto">
      <DialogHeader><DialogTitle>{name} の管理情報</DialogTitle><DialogDescription className="[overflow-wrap:anywhere]">{row.id} · 保存すると以前の内容は履歴に残ります。</DialogDescription></DialogHeader>
      <div className="grid gap-3 text-sm sm:grid-cols-2">
        <label className="space-y-1"><span className="text-xs text-muted-foreground">状態</span>
          <AppSelect aria-label="状態" value={draft.status} onValueChange={value => set("status", value as LifecycleStatus)}>{STATUS_ORDER.map(id => <option key={id} value={id}>{statusLabel(view, id)}</option>)}</AppSelect></label>
        <label className="space-y-1"><span className="text-xs text-muted-foreground">用途タグ（カンマ区切り・8個まで）</span>
          <Input value={tags} onChange={event => { setFailed(null); setTags(event.target.value); }} placeholder="例: ローカル会話, 創作" aria-invalid={parsedTags.length > 8 || parsedTags.some(tag => tag.length > 24)} /></label>
        <label className="space-y-1 sm:col-span-2"><span className="text-xs text-muted-foreground">用途（自由記述・200文字まで）</span>
          <Input value={draft.usage} onChange={event => set("usage", event.target.value)} maxLength={200} /></label>
        <label className="space-y-1 sm:col-span-2"><span className="text-xs text-muted-foreground">採否理由（300文字まで）</span>
          <Textarea value={draft.reason} onChange={event => set("reason", event.target.value)} maxLength={300} rows={2} /></label>
        <label className="space-y-1"><span className="text-xs text-muted-foreground">導入日</span>
          <Input type="date" value={draft.introduced_on ?? ""} onChange={event => set("introduced_on", event.target.value || null)} /></label>
        <label className="space-y-1"><span className="text-xs text-muted-foreground">最終評価日</span>
          <Input type="date" value={draft.last_evaluated_on ?? ""} onChange={event => set("last_evaluated_on", event.target.value || null)} /></label>
      </div>
      <fieldset className="space-y-2 border-t border-border-subtle pt-3">
        <legend className="flex w-full items-center justify-between text-sm font-medium">性能の記録<Button size="sm" variant="ghost" disabled={draft.measurements.length >= 12} onClick={() => set("measurements", [{ kind: "measured", measured_on: null, metrics: "", conditions: "", source: "" }, ...draft.measurements])}><Plus className="size-3.5" />追加</Button></legend>
        {!draft.measurements.length && <p className="text-xs text-muted-foreground">記録はありません。未計測の値は入力しないでください。</p>}
        {draft.measurements.map((item, index) => <div key={index} className="grid gap-2 rounded-[6px] border border-border-subtle p-2 text-sm sm:grid-cols-[9rem_9rem_1fr_auto]">
          <AppSelect aria-label={"記録" + (index + 1) + "の種別"} value={item.kind} onValueChange={value => setMeasurement(index, { kind: value as LifecycleMeasurement["kind"] })}><option value="measured">実測</option><option value="reported">申告・過去記録</option></AppSelect>
          <Input type="date" aria-label={"記録" + (index + 1) + "の測定日"} value={item.measured_on ?? ""} onChange={event => setMeasurement(index, { measured_on: event.target.value || null })} />
          <span className="hidden sm:block" aria-hidden="true" />
          <Button size="sm" variant="ghost" aria-label={"記録" + (index + 1) + "を削除"} onClick={() => set("measurements", draft.measurements.filter((_, i) => i !== index))}><Trash2 className="size-3.5" /></Button>
          <Textarea className="min-h-14 sm:col-span-4" rows={2} aria-label={"記録" + (index + 1) + "の実測性能"} placeholder="実測性能（例: 生成 300 tok/s・TTFT 0.2 秒）" value={item.metrics} maxLength={400} aria-invalid={!item.metrics.trim()} onChange={event => setMeasurement(index, { metrics: event.target.value })} />
          <Textarea className="min-h-14 sm:col-span-4" rows={2} aria-label={"記録" + (index + 1) + "の測定条件"} placeholder="測定条件（GPU・context・MTP・出力長など）" value={item.conditions} maxLength={400} onChange={event => setMeasurement(index, { conditions: event.target.value })} />
          <Input className="sm:col-span-4" aria-label={"記録" + (index + 1) + "の根拠"} placeholder="根拠（証跡のパス・URL）" value={item.source} maxLength={400} onChange={event => setMeasurement(index, { source: event.target.value })} />
        </div>)}
      </fieldset>
      {invalid && <p role="alert" className="text-xs text-destructive">入力を確認してください（タグは8個・各24文字まで、性能の記録は実測性能が必須）。</p>}
      {failed !== null && !busy && <p role="alert" className="text-xs text-destructive [overflow-wrap:anywhere]">保存できませんでした{failed ? "（" + failed + "）" : ""}。入力内容は保持しています。</p>}
      <DialogFooter className="sticky -bottom-4 z-10 bg-card"><Button variant="ghost" disabled={busy} onClick={onClose}>キャンセル</Button><Button disabled={busy || invalid} onClick={() => void save()}>{busy ? "保存中…" : "保存"}</Button></DialogFooter>
    </DialogContent>
  </Dialog>;
}

function LifecycleHistory({ row, view, onClose }: { row: LifecycleRow; view: ModelLifecycleView; onClose: () => void }) {
  const at = (value: string) => value ? new Date(value).toLocaleString("ja-JP") : "—";
  return <Dialog open onOpenChange={open => { if (!open) onClose(); }}>
    <DialogContent size="2xl" className="max-h-[calc(100dvh-2rem)] overflow-y-auto">
      <DialogHeader><DialogTitle>{row.record?.label || row.label} の変更履歴</DialogTitle><DialogDescription>置き換えられた以前の内容です（新しい順・最大{row.history.length}件表示 / 全{row.history_count}件）。</DialogDescription></DialogHeader>
      <ol className="space-y-2 text-sm">{row.history.map((item: LifecycleHistoryItem, index) => <li key={index} className="space-y-1 rounded-[6px] border border-border-subtle p-2">
        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground"><LifecycleStatusBadge status={item.status} label={statusLabel(view, item.status)} /><span>置換 {at(item.replaced_at)}</span><span>（記録 {at(item.updated_at)}）</span></div>
        {item.tags.length > 0 && <p className="text-xs">タグ: {item.tags.join(", ")}</p>}
        {item.usage && <p className="text-xs">用途: {item.usage}</p>}
        {item.reason && <p className="text-xs">採否理由: {item.reason}</p>}
        <p className="text-xs tabular-nums text-muted-foreground">導入 {item.introduced_on ?? "—"} · 評価 {item.last_evaluated_on ?? "—"}</p>
        {item.measurements.map((measurement, i) => <div key={i} className="text-xs"><MeasurementSummary item={measurement} /></div>)}
      </li>)}</ol>
    </DialogContent>
  </Dialog>;
}
