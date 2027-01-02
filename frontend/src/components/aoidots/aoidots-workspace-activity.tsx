"use client";

import { useEffect, useRef, type RefObject } from "react";
import useSWR from "swr";
import { CirclePlay, X, CircleDashed, RotateCcw } from "lucide-react";
import { withBasePath } from "@/lib/base-path";
import type { AoiDotsJobSummary } from "@/lib/aoidots-api";
import type { components } from "@/lib/api-types.gen";
import { dateMs, formatClock } from "./aoidots-workspace-team";
import { ProviderIcon, providerBrand } from "@/components/icons/provider-icons";
import { RunDetails } from "./aoidots-execution-timeline";
import { attemptStatusLabel, readableStepTitle, stepStatusLabel } from "@/lib/job-display";

export type Timeline = components["schemas"]["ExecutionTimelineResponse"];
export type Run = components["schemas"]["TimelineRun"];
const elapsed = (ms: number) => {
  const seconds = Math.floor(ms / 1000);
  const minutes = Math.floor(seconds / 60);
  return minutes >= 60 ? Math.floor(minutes / 60) + "h" + minutes % 60 + "m" : minutes > 0 ? minutes + "分" : seconds + "秒";
};
export const running = (run: Run) => run.status === "running" && !run.stale && run.dispatched !== false && !run.ended_at;
const waiting = (run: Run) => ["waiting", "pending", "queued", "claimed"].includes(run.status) && !run.stale && !running(run);
const agentName = (run: Run) => run.agent_name || run.assignment || run.role || "担当不明";

export function useWorkspaceTimeline(enabled: boolean) {
  return useSWR<Timeline>(enabled ? "aoidots-workspace-timeline" : null, async () => {
    const response = await fetch(withBasePath("/api/python-proxy/aoidots/execution-timeline?range=24h"), { credentials: "include", cache: "no-store" });
    if (!response.ok) throw new Error("HTTP " + response.status);
    return response.json() as Promise<Timeline>;
  }, { refreshInterval: 15000, dedupingInterval: 2000, shouldRetryOnError: false, revalidateOnFocus: true });
}

export function ActivitySummary({ data }: { data: Timeline }) {
  const failed = data.runs.filter(run => run.status === "failed" && !run.stale).length;
  const stale = data.runs.filter(run => run.stale).length;
  const enabled = data.candidates?.filter(candidate => candidate.enabled).length;
  return <div className="space-y-1.5 border-t border-border-subtle/70 px-3 py-2 text-[11px]">
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-muted-foreground">
      <span className="font-medium">直近24時間</span>
      <span className={failed || stale ? "text-warning" : ""}>失敗 {failed} · 終了未確認 {stale}</span>
    </div>
    {!!data.candidates?.length && <details><summary className="cursor-pointer text-muted-foreground hover:text-foreground">モデル経路　有効 {enabled}/{data.candidates.length}</summary>
      <div className="mt-1 max-h-32 overflow-auto">{data.candidates.map(candidate => <div key={candidate.id} className="flex items-center gap-2 border-t border-border-subtle/60 py-1"><span className="min-w-0 flex-1 truncate" title={candidate.label}>{candidate.label}</span><span className={candidate.enabled ? "text-success" : "text-muted-foreground"}>{candidate.enabled ? "有効" : "無効"}</span></div>)}</div>
    </details>}
  </div>;
}

/** 一覧用の短いモデル表記。プロバイダー応答で確認できていないモデルは文字ではなく ◌ の印で示す。 */
export function RunModel({ run, className = "" }: { run: Run; className?: string }) {
  const multiple = run.model_source === "multiple";
  const model = multiple ? "複数モデル（内訳不明）" : run.model || "モデル不明";
  const verified = run.model_source === "provider_response";
  const note = run.model_source === "requested_route" ? "要求・未確認（要求した経路のモデル）" : "プロバイダー応答で未確認（記録上のモデル）";
  const text = [run.executor, model].filter(Boolean).join(" · ");
  return <span data-testid="aoidots-run-model" className={"inline-flex min-w-0 items-center gap-1 " + className} title={text + (verified || !run.model || multiple ? "" : "（" + note + "）")}>
    <span className="min-w-0 truncate">{text}</span>
    {!verified && !!run.model && !multiple && <CircleDashed role="img" aria-label={note} className="size-3 shrink-0 opacity-80" />}
  </span>;
}

/** 同じ Job・同じ工程の何本目の実行か。直前の実行が失敗していれば再試行として示す。 */
export function attemptInfo(run: Run, runs: Run[]) {
  if (!run.job_id || !run.step_title) return null;
  const same = runs.filter(other => other.job_id === run.job_id && other.step_title === run.step_title && Number.isFinite(dateMs(other.started_at)))
    .sort((a, b) => dateMs(a.started_at) - dateMs(b.started_at) || a.id.localeCompare(b.id));
  const index = same.findIndex(other => other.id === run.id);
  if (index <= 0) return null;
  return { number: index + 1, previousFailed: same[index - 1].status === "failed" };
}

export const runProviderId = (run: Run) => providerBrand(run.provider ?? "") !== "generic" ? run.provider ?? "" : run.executor ?? "";
export { elapsed as formatElapsed };

function ModelText({ run }: { run: Run }) {
  const model = run.model_source === "multiple" ? "複数モデル（内訳不明）" : run.model ?? "モデル不明";
  const suffix = run.model_source === "requested_route" ? "（要求・未確認）" : "";
  return <span className="block truncate text-[11px] leading-4 text-muted-foreground" title={[run.executor, model + suffix].filter(Boolean).join(" · ")}>{[run.executor, model + suffix].filter(Boolean).join(" · ")}</span>;
}

/** 実行記録の状態語。未知の状態も英字のまま出さない。 */
export function runStateLabel(run: Run) {
  return run.stale ? "終了記録なし" : running(run) ? "実行中" : waiting(run) ? "待機中" : run.status === "completed" ? "完了" : attemptStatusLabel(run.status);
}

/**
 * 実行記録の工程名。左の Job 一覧（jobStepText）と同じ規則で、英字の内部キーは出さない。
 * キーしか無い場合は Job の工程の並びから「工程 n/N · 状態」で示し、並びが分からなければ Job 名で示す。
 * run.title は API 上 Job 名なので工程名の候補にしない（同じ Job の並列工程が区別できなくなる）。
 */
export function runStepText(run: Run, job?: AoiDotsJobSummary | null) {
  const readable = readableStepTitle(run.step_title);
  if (readable) return readable;
  const steps = job?.step_states ?? [];
  const key = run.step_title?.trim();
  const index = key ? steps.findIndex(step => step.title?.trim() === key) : -1;
  if (index >= 0) return "工程 " + (index + 1) + "/" + steps.length + " · " + stepStatusLabel(steps[index].status);
  if (running(run) && readableStepTitle(job?.last_progress)) return job!.last_progress!.trim();
  const jobTitle = job?.title?.trim() || run.title?.trim();
  if (jobTitle) return jobTitle;
  return "工程名なし";
}

function RunState({ run }: { run: Run }) {
  const label = runStateLabel(run);
  const tone = running(run) ? "text-success" : waiting(run) ? "text-warning" : run.status === "failed" && !run.stale ? "text-destructive" : "text-muted-foreground";
  return <span className={"inline-flex items-center gap-1 whitespace-nowrap text-[11px] " + tone}><span aria-hidden="true" className="size-1.5 shrink-0 rounded-full bg-current" />{label}</span>;
}

export type TimelinePeriod = 0.5 | 2 | 24;
type Interval = { run: Run; start: number; end: number; knownDuration: boolean };
export type TimelineLane = { key: string; name: string; model: string; color: string; tracks: Interval[][]; running: boolean; duration: number; hasUnknownEnd: boolean };

const PALETTE = ["var(--chart-1)", "var(--chart-2)", "var(--chart-3)", "var(--chart-4)", "var(--chart-5)", "var(--info)", "var(--success)", "var(--muted-foreground)"];
function colorFor(name: string) {
  let hash = 0;
  for (const char of name) hash = (Math.imul(hash, 31) + (char.codePointAt(0) ?? 0)) >>> 0;
  return PALETTE[hash % PALETTE.length];
}
function modelLabel(run: Run) {
  const model = run.model_source === "multiple" ? "複数モデル（内訳不明）" : run.model || "モデル不明";
  return [run.executor, model + (run.model_source === "requested_route" ? "（要求・未確認）" : "")].filter(Boolean).join(" · ");
}
function unionDuration(intervals: Interval[]) {
  let end = -Infinity, total = 0;
  for (const part of intervals.filter(x => x.knownDuration).sort((a,b) => a.start - b.start)) {
    total += Math.max(0, part.end - Math.max(part.start, end));
    end = Math.max(end, part.end);
  }
  return total;
}

/** Use only actual time records; unstarted plan rows never become artificial agent bars. */
export function buildTimelineLanes(runs: Run[], start: number, end: number): TimelineLane[] {
  if (!Number.isFinite(start) || !Number.isFinite(end) || start >= end) return [];
  const groups = new Map<string, { name: string; model: string; color: string; intervals: Interval[] }>();
  for (const run of new Map(runs.map(run => [run.id, run])).values()) {
    const begun = dateMs(run.started_at);
    if (!Number.isFinite(begun) || begun > end || run.dispatched === false) continue;
    const ended = dateMs(run.ended_at);
    const knownDuration = Number.isFinite(ended) && ended >= begun || running(run);
    const finished = Number.isFinite(ended) && ended >= begun ? ended : running(run) ? end : begun;
    if (finished < start) continue;
    const name = agentName(run), model = modelLabel(run);
    const key = JSON.stringify([name, run.role ?? "", run.executor ?? "", model]);
    const group = groups.get(key) ?? { name, model, color: colorFor(name + (run.role ?? "")), intervals: [] };
    group.intervals.push({ run, start: Math.max(start, begun), end: Math.min(end, finished), knownDuration });
    groups.set(key, group);
  }
  return [...groups].map(([key, group]) => {
    const intervals = group.intervals.sort((a,b) => a.start - b.start || a.end - b.end || a.run.id.localeCompare(b.run.id));
    const tracks: Interval[][] = [];
    for (const part of intervals) {
      const track = tracks.find(items => items[items.length - 1].end <= part.start);
      if (track) track.push(part); else tracks.push([part]);
    }
    return { key, name: group.name, model: group.model, color: group.color, tracks,
      running: intervals.some(part => running(part.run)), duration: unionDuration(intervals),
      hasUnknownEnd: intervals.some(part => !part.knownDuration) };
  }).sort((a,b) => Number(b.running) - Number(a.running) || a.name.localeCompare(b.name, "ja") || a.model.localeCompare(b.model));
}

export function MiniTimeline({ data, jobs, selected, selectedIds, scope, setScope, period, setPeriod, expanded, onExpand, focused, setFocused, detailHeadingRef, error = false }: {
  data?: Timeline; jobs?: AoiDotsJobSummary[]; selected: AoiDotsJobSummary | null; selectedIds: Set<string> | null;
  scope: "selected" | "all"; setScope: (scope: "selected" | "all") => void;
  period: TimelinePeriod; setPeriod: (period: TimelinePeriod) => void;
  detailHeadingRef?: RefObject<HTMLHeadingElement | null>;
  expanded?: boolean; onExpand?: () => void; focused: string | null; setFocused: (id: string | null) => void; error?: boolean;
}) {
  const end = dateMs(data?.to);
  const start = end - period * 3600000;
  const all = (data?.runs ?? []).filter(run => !selectedIds || !!run.job_id && selectedIds.has(run.job_id));
  const lanes = buildTimelineLanes(all, start, end);
  const selectedRun = all.find(run => run.id === focused);
  const detailRef = useRef<HTMLDivElement>(null);
  // ダイアログの初期フォーカス後に選択した詳細を表示し、定期更新ではスクロールを動かさない。
  useEffect(() => {
    if (!expanded || !selectedRun?.id) return;
    const frame = requestAnimationFrame(() => detailRef.current?.scrollIntoView({ block: "nearest", inline: "nearest" }));
    return () => cancelAnimationFrame(frame);
  }, [expanded, selectedRun?.id]);
  const validTime = Number.isFinite(start) && Number.isFinite(end) && end > start;
  const pct = (at: number) => Math.min(100, Math.max(0, (at - start) / (end - start) * 100));
  const activeRuns = all.filter(running);
  const activeCount = activeRuns.length;
  const pendingCount = all.filter(waiting).length;
  const labelWidth = expanded ? "w-48 shrink-0" : "w-[42%] max-w-36 shrink-0";
  const updateScope = (next: "selected" | "all") => { setFocused(null); setScope(next); };
  const jobById = new Map((jobs ?? []).map(job => [job.id, job]));
  if (selected && !jobById.has(selected.id)) jobById.set(selected.id, selected);
  const stepOf = (run: Run) => runStepText(run, run.job_id ? jobById.get(run.job_id) : null);
  // 工程番号だけではどの Job か分からないため、行の title と実行詳細で Job 名を補う。
  const jobNameBeside = (run: Run) => {
    const name = (run.job_id ? jobById.get(run.job_id)?.title?.trim() : "") || run.title?.trim() || "";
    return name === stepOf(run) ? "" : name;
  };
  return <section aria-label="稼働タイムライン" className={"min-w-0 px-2.5 py-2 " + (expanded ? "flex min-h-0 flex-1 flex-col overflow-auto" : "")} data-testid="aoidots-mini-gantt">
    {data && <div className="mb-2" data-testid="aoidots-current-runs">
      <div className="flex items-baseline gap-1.5 px-0.5 pb-1">
        <h3 className="text-xs font-semibold">現在の実行</h3>
        <span className={"text-xs tabular-nums " + (activeCount ? "font-medium text-success" : "text-muted-foreground")}>{activeCount}</span>
        <span className={"ml-auto text-[11px] tabular-nums " + (pendingCount ? "text-warning" : "text-muted-foreground")}>待機 {pendingCount}</span>
      </div>
      {activeRuns.length > 0 ? <ul className={"space-y-px overflow-auto " + (expanded ? "max-h-64" : "max-h-[8.75rem]")} aria-label="現在の実行">
        {activeRuns.map(run => {
          const begun = dateMs(run.started_at);
          const duration = Number.isFinite(begun) && validTime && begun <= end ? elapsed(end - begun) : "時刻不明";
          const attempt = attemptInfo(run, data.runs);
          const step = stepOf(run);
          return <li key={run.id}><button type="button" data-testid="aoidots-current-run" data-run-id={run.id} onClick={() => { setFocused(run.id); if (!expanded) onExpand?.(); }} aria-pressed={focused === run.id}
            aria-label={[agentName(run), step, modelLabel(run), duration, attempt ? "試行 " + attempt.number + (attempt.previousFailed ? "・前回失敗" : "") : ""].filter(Boolean).join(" · ")}
            className={"flex w-full min-w-0 items-center gap-2 rounded-[6px] px-1.5 py-1 text-left hover:bg-accent/70 focus-visible:outline-2 focus-visible:outline-ring aria-pressed:bg-accent " + (selectedIds?.has(run.job_id ?? "") || (!selectedIds && selected && run.job_id === selected.id) ? "bg-primary/5" : "")}>
            <span className="flex size-6 shrink-0 items-center justify-center rounded-md bg-muted text-foreground/80" aria-hidden="true"><ProviderIcon id={runProviderId(run)} /></span>
            <span className="min-w-0 flex-1 leading-4">
              <span className="flex min-w-0 items-baseline gap-1 text-xs"><span className="max-w-[48%] shrink-0 truncate font-semibold" title={agentName(run)}>{agentName(run)}</span><span className="min-w-0 truncate text-foreground/80" title={[step, jobNameBeside(run)].filter(Boolean).join(" · ")}>{step}</span></span>
              <span className="flex min-w-0 items-center gap-1.5 text-[11px] text-muted-foreground"><RunModel run={run} />{attempt && <span className={"inline-flex shrink-0 items-center gap-0.5 " + (attempt.previousFailed ? "text-warning" : "")} title={attempt.previousFailed ? "同じ工程の前回の実行が失敗し、再試行しています" : "同じ工程の " + attempt.number + " 本目の実行"}><RotateCcw className="size-3" aria-hidden="true" />試行 {attempt.number}{attempt.previousFailed ? " · 前回失敗" : ""}</span>}</span>
            </span>
            <span className="shrink-0 self-start pt-0.5 text-[11px] tabular-nums text-success">{duration}</span>
          </button></li>;
        })}
      </ul> : <p className="px-0.5 text-xs text-muted-foreground">現在の実行記録はありません</p>}
    </div>}
    <div className="flex min-w-0 flex-wrap items-center gap-1.5 border-t border-border-subtle/70 pt-2 text-[11px]">
      <h3 className="mr-0.5 px-0.5 text-xs font-semibold text-foreground">履歴</h3>
      <div className="inline-flex rounded-[7px] bg-muted p-0.5" role="group" aria-label="タイムラインの対象">
        {(["all", "selected"] as const).map(value => <button key={value} type="button" disabled={value === "selected" && !selected} aria-pressed={(selected ? scope : "all") === value} onClick={() => updateScope(value)} className={"rounded px-1.5 py-0.5 disabled:opacity-40 " + ((selected ? scope : "all") === value ? "bg-background font-medium text-foreground shadow-sm" : "text-muted-foreground hover:bg-accent")}>{value === "all" ? "全体" : "選択Job"}</button>)}
      </div>
      <span className="min-w-0 flex-1 truncate text-muted-foreground" title={scope === "selected" ? selected?.title : "すべての仕事"}>JST</span>
      <div className="inline-flex shrink-0 rounded-[7px] bg-muted p-0.5" role="group" aria-label="タイムラインの期間">
        {([[0.5, "30分"], [2, "2h"], [24, "24h"]] as const).map(([value, label]) => <button key={value} type="button" title={value === 0.5 ? "直近30分" : "直近" + value + "時間"} aria-pressed={period === value} onClick={() => { setFocused(null); setPeriod(value); }} className={"rounded px-1.5 py-0.5 " + (period === value ? "bg-background font-medium text-foreground shadow-sm" : "text-muted-foreground hover:bg-accent")}>{label}</button>)}
      </div>
    </div>
    {scope === "selected" && selected && <p className="mt-1 truncate text-[10px] text-muted-foreground" title={selected.title}>{selected.title}</p>}
    {validTime && lanes.length > 0 ? <div className={"mt-2 " + (expanded ? "min-w-[30rem]" : "")}>
      <div className="flex items-end gap-1.5 pb-1 text-[10px] text-muted-foreground">
        <span className={labelWidth}>担当 / モデル</span>
        <div className="flex min-w-0 flex-1 justify-between tabular-nums" aria-label="時間軸 JST">
          {[0, .5, 1].map(n => <span key={n}>{formatClock(new Date(start + (end - start) * n).toISOString(), false)}</span>)}
        </div>
      </div>
      {lanes.map(lane => <div key={lane.key} data-testid="aoidots-timeline-lane" data-running={String(lane.running)} className="flex min-w-0 items-center gap-1.5 border-t border-border-subtle/50 py-1.5">
        <div className={labelWidth} title={lane.name + " · " + lane.model}>
          <div className="flex min-w-0 items-center gap-1">
            <span className="size-2 shrink-0 rounded-sm" style={{ backgroundColor: lane.color }} aria-hidden="true"/>
            <span className="min-w-0 flex-1 truncate text-[11px] font-medium" title={lane.name}>{lane.name}</span>
            {lane.running && <CirclePlay className="size-3 shrink-0 text-success" aria-label="実行中"/>}
          </div>
          <div className="flex min-w-0 items-center gap-1 text-[10px] leading-3.5 text-muted-foreground">
            <span className="min-w-0 flex-1 truncate" title={lane.model}>{lane.model}</span>
            <span className="shrink-0 tabular-nums" title="表示期間内の実行時間（重複時間を除く）">{lane.hasUnknownEnd && !lane.duration ? "—" : elapsed(lane.duration)}{lane.hasUnknownEnd && lane.duration > 0 ? "+" : ""}</span>
          </div>
        </div>
        <div className="relative min-w-0 flex-1 space-y-0.5 border-r border-dashed border-primary/60" style={{ backgroundImage: "linear-gradient(to right, var(--border-subtle) 1px, transparent 1px)", backgroundSize: "50% 100%" }}>
          {lane.tracks.map((track, i) => <div key={i} className={"relative " + (expanded ? "h-6" : "h-4")}>
            {track.map(part => {
              const run = part.run, left = Math.min(pct(part.start), 99.8), width = Math.max(0, pct(part.end) - left);
              const live = running(run);
              const state = run.stale || !part.knownDuration ? "終了未確認" : runStateLabel(run);
              const label = [lane.name, lane.model, stepOf(run), formatClock(run.started_at, true), live ? "現在まで" : run.ended_at ? formatClock(run.ended_at, true) : "終了不明", state].filter(Boolean).join(" · ");
              return <button key={run.id} data-testid="aoidots-timeline-bar" data-run-id={run.id} data-running={String(live)} type="button" title={label} aria-label={label} aria-pressed={focused === run.id} onClick={() => { setFocused(run.id); if (!expanded) onExpand?.(); }}
                className="absolute inset-y-0 rounded-[4px] focus-visible:outline-2 focus-visible:outline-ring hover:brightness-110 aria-pressed:ring-2 aria-pressed:ring-foreground"
                style={{ left: left + "%", width: width + "%", minWidth: "2px", backgroundColor: live ? "var(--primary)" : run.status === "failed" ? "var(--destructive)" : waiting(run) ? "var(--warning)" : lane.color, opacity: part.knownDuration ? (live || run.status === "failed" ? 1 : .65) : .55,
                  boxShadow: live ? "inset 0 0 0 1px var(--foreground)" : run.status === "failed" ? "inset 0 0 0 2px var(--destructive)" : undefined,
                  backgroundImage: !part.knownDuration ? "repeating-linear-gradient(135deg,transparent 0 2px,var(--muted-foreground) 2px 3px)" : undefined }} />;
            })}
          </div>)}
        </div>
      </div>)}
      <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] text-muted-foreground">
        <span className="inline-flex items-center gap-1"><span className="size-2.5 rounded-[2px] bg-primary ring-1 ring-foreground/60"/>実行中</span>
        <span className="inline-flex items-center gap-1"><span className="size-2.5 rounded-[2px] bg-destructive"/>失敗</span>
        <span className="inline-flex items-center gap-1"><span className="size-2.5 rounded-[2px] bg-warning"/>待機</span><span>その他＝担当色 · JST</span>
        <span className="ml-auto">期間内の実行時間</span>
      </div>
    </div> : <p className="py-2 text-xs text-muted-foreground">{error && !data ? "実行記録を取得できませんでした。" : !data ? "稼働履歴を取得中…" : "この期間の実行記録はありません。"}</p>}
    {data?.capacity?.limit != null && <p className="mt-1.5 truncate text-[10px] tabular-nums text-muted-foreground" title="GPT dots VMの使用枠。全エージェントの稼働枠とは異なります。">{data.capacity.name} {data.capacity.busy ?? "—"}/{data.capacity.limit}</p>}
    {data?.truncated && <p role="status" className="mt-1 text-[10px] text-warning">取得件数の上限に達しています。</p>}
    {expanded && selectedRun && <div ref={detailRef} className="mt-3 shrink-0 rounded-md border border-border-subtle bg-surface-container-low p-3"><div className="flex items-center gap-2"><h4 ref={detailHeadingRef} tabIndex={-1} className="flex-1 text-sm font-medium focus-visible:outline-ring">{agentName(selectedRun)} · {stepOf(selectedRun)}</h4><button type="button" aria-label="実行詳細を閉じる" onClick={() => setFocused(null)}><X className="size-4" /></button></div>{jobNameBeside(selectedRun) && <p className="truncate text-[11px] leading-4 text-muted-foreground" title={jobNameBeside(selectedRun)}>Job：{jobNameBeside(selectedRun)}</p>}<RunState run={selectedRun} /><ModelText run={selectedRun} /><RunDetails run={selectedRun} /></div>}
    {expanded && <p className="mt-2 text-[11px] text-muted-foreground">未開始の工程は時間バーに含めません。終了時刻が不明な実行は開始位置に印を付け、実行時間には加算しません。</p>}
    {expanded && all.filter(run => running(run) && !Number.isFinite(dateMs(run.started_at))).map(run => <div key={run.id} className="mt-1 flex min-w-0 gap-2 border-t border-border-subtle py-1 text-xs"><span className="min-w-0 flex-1 truncate">{agentName(run)} · {stepOf(run)}</span><RunState run={run}/><span className="text-muted-foreground">開始時刻不明</span></div>)}
  </section>;
}
