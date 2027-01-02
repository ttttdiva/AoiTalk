"use client";

import { useEffect, useMemo, useRef, useState } from "react";
import { withBasePath } from "@/lib/base-path";
import { Activity, ChevronDown, ChevronRight, Clock3, Radio, X } from "lucide-react";
import type { AoiDotsJobSummary } from "@/lib/aoidots-api";
import { AppSelect } from "@/components/ui/app-select";
import type { components } from "@/lib/api-types.gen";

type Run = components["schemas"]["TimelineRun"];
type Timeline = components["schemas"]["ExecutionTimelineResponse"];
const formatter = new Intl.DateTimeFormat("ja-JP", { timeZone: "Asia/Tokyo", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" });
const dateLabel = (value: string | null | undefined) => {
  if (!value || !Number.isFinite(Date.parse(value))) return "不明";
  return formatter.format(new Date(value));
};
const show = (value: unknown): string => value == null || value === "" ? "不明" : typeof value === "object" ? JSON.stringify(value, null, 2) : String(value);
const statusLabel: Record<string, string> = { running: "実行中", waiting: "待機中", pending: "待機中", queued: "待機中", failed: "失敗", completed: "完了", succeeded: "完了", cancelled: "中止" };
const statusClass = (status: string) => status === "failed" ? "bg-destructive" : ["waiting", "pending", "queued"].includes(status) ? "bg-warning" : status === "running" ? "bg-info" : ["completed", "succeeded"].includes(status) ? "bg-success" : "bg-muted-foreground";
const modelLabel = (run: Run) => run.model_source === "provider_response" ? `実績: ${run.model || "モデル不明"}` : run.model_source === "requested_route" ? `要求: ${run.model || "モデル不明"}（応答未確認）` : run.model_source === "multiple" ? "実績: 複数モデル（内訳不明）" : "実績: モデル不明";
const effortLabel = (run: Run) => run.effort_source === "observed" ? `実績 effort: ${show(run.effort)}` : run.effort_source === "requested_route" ? `要求 effort: ${show(run.effort)}（未確認）` : "effort 不明";

export function RunDetails({ run }: { run: Run }) {
  return <details className="mt-1 text-xs text-text-secondary">
    <summary className="cursor-pointer">詳細</summary>
    <dl className="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 whitespace-pre-wrap break-words">
      <dt>Job</dt><dd>{show(run.job_id)}</dd><dt>Task</dt><dd>{show(run.task_id)}</dd><dt>工程</dt><dd>{show(run.step_title)}</dd><dt>役割 / 担当</dt><dd>{show(run.role)} / {show(run.assignment)} / {show(run.agent_name)}</dd>
      <dt>開始 / 終了（JST）</dt><dd>{dateLabel(run.started_at)} / {run.ended_at ? dateLabel(run.ended_at) : "未記録"}</dd>
      <dt>provider / effort</dt><dd>{show(run.provider)} / {effortLabel(run)}</dd>
      <dt>ハーネス</dt><dd>{show(run.executor)}</dd>
      <dt>送出</dt><dd>{run.dispatched === true ? "送出済み" : run.dispatched === false ? "未送出" : "不明"}</dd>
      <dt>選択時の候補 provider / model / effort</dt><dd>{show(run.selected_provider)} / {show(run.selected_model)} / {show(run.selected_effort)}</dd>
      <dt>スコア</dt><dd>{run.score ? `基本 ${show(run.score.base)} / 調整 ${show(run.score.adjustment)} / 実効 ${show(run.score.effective)} / 用途 ${show(run.score.use)} / 台帳 ${show(run.score.ledger_id)}` : "不明"}</dd><dt>選択理由</dt><dd>{show(run.route_reason)}</dd>
      {run.waiting_reason ? <><dt>待機理由</dt><dd>{run.waiting_reason}</dd></> : null}
      {run.failure_class ? <><dt>失敗の種類</dt><dd>{run.failure_class}</dd></> : null}
    </dl>
  </details>;
}

function activeRun(run: Run) {
  return run.status === "running" && !run.stale && run.dispatched !== false;
}

function groupRuns(runs: Run[], key: (run: Run) => string) {
  const groups = new Map<string, Run[]>();
  for (const run of runs) {
    const id = key(run);
    const existing = groups.get(id);
    if (existing) existing.push(run);
    else groups.set(id, [run]);
  }
  return Array.from(groups.values());
}

const runStatus = (run: Run) => run.stale ? "終了記録なし（再起動前）" : statusLabel[run.status] ?? run.status;
const runTime = (run: Run) => Date.parse(run.started_at ?? "");
const runEnd = (run: Run, now: number) => {
  const finish = Date.parse(run.ended_at ?? "");
  return Number.isFinite(finish) ? Math.max(runTime(run), finish) : activeRun(run) ? now : runTime(run);
};

/** Separate overlapping attempts even when the same Agent/model is reused. */
export function packTimelineLane(runs: Run[], end: number): Run[][] {
  const tracks: Run[][] = [];
  for (const run of [...runs].sort((a, b) => runTime(a) - runTime(b))) {
    const track = tracks.find(items => runEnd(items[items.length - 1], end) <= runTime(run));
    if (track) track.push(run); else tracks.push([run]);
  }
  return tracks;
}
const durationLabel = (run: Run) => {
  const duration = (Date.parse(run.ended_at ?? "") - runTime(run)) / 1000;
  if (!Number.isFinite(duration) || duration < 0) return "";
  return duration < 60 ? Math.round(duration) + "秒" : Math.floor(duration / 60) + "分" + Math.floor(duration % 60) + "秒";
};

export function AoiDotsExecutionTimeline({ enabled = true, presentation = "compact", jobOptions = [] }: { enabled?: boolean; presentation?: "compact" | "timeline" | "agents"; jobOptions?: AoiDotsJobSummary[] }) {
  const [expanded, setExpanded] = useState(false);
  const [jobScope, setJobScope] = useState("");
  const [focusedRunId, setFocusedRunId] = useState<string | null>(null);
  const workspace = presentation !== "compact";
  const [range, setRange] = useState<"1h" | "24h">("1h");
  const [data, setData] = useState<Timeline | null>(null);
  const [error, setError] = useState("");
  const requestSequence = useRef(0);
  useEffect(() => {
    if (!enabled) return;
    const controller = new AbortController();
    const load = async () => {
      const sequence = ++requestSequence.current;
      try {
        const response = await fetch(withBasePath("/api/python-proxy/aoidots/execution-timeline?range=" + range), { credentials: "include", cache: "no-store", signal: controller.signal });
        if (!response.ok) throw new Error("HTTP " + response.status);
        const result = await response.json() as Timeline;
        if (!controller.signal.aborted && sequence === requestSequence.current) {
          setData(result);
          setError("");
        }
      } catch (e) {
        if (!controller.signal.aborted && sequence === requestSequence.current) {
          setData(null);
          setError(e instanceof Error ? e.message : "取得に失敗しました");
        }
      }
    };
    void load();
    const timer = window.setInterval(() => void load(), 30000);
    return () => { controller.abort(); window.clearInterval(timer); };
  }, [enabled, range]);
  const runs = useMemo(() => [...(data?.runs ?? [])].filter(run => !jobScope || run.job_id === jobScope).sort((a, b) => (runTime(b) || 0) - (runTime(a) || 0)), [data, jobScope]);
  const active = runs.filter(activeRun);
  const focusedRun = runs.find(run => run.id === focusedRunId);
  const activeModels = [...new Set(active.map(modelLabel))];
  const start = Date.parse(data?.from ?? "");
  const end = Date.parse(data?.to ?? "");
  const validRange = Number.isFinite(start) && Number.isFinite(end) && end > start;
  const lanes = groupRuns(runs.filter((run) => Number.isFinite(runTime(run))), (run) => JSON.stringify(workspace ? [run.agent_name, run.assignment, run.role, run.model, run.model_source, run.executor] : [run.model, run.model_source, run.executor]));
  const jobs = groupRuns(runs, (run) => run.job_id ?? run.task_id ?? run.id);
  const capacity = data?.capacity;
  const jobNames = new Map(jobOptions.map(job => [job.id, job.title]));
  for (const run of data?.runs ?? []) if (run.job_id && !jobNames.has(run.job_id)) jobNames.set(run.job_id, run.title || run.job_id);
  const percent = (at: number) => Math.max(0, Math.min(100, (at - start) / (end - start) * 100));
  return (
    <section data-testid="aoidots-execution-timeline" className={workspace ? "flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden text-sm" : "min-w-0 shrink-0 border-b border-border text-xs"}>
      {!workspace ? <button type="button" data-testid="aoidots-open-timeline" aria-expanded={expanded} aria-controls="aoidots-inline-history" onClick={() => setExpanded((value) => !value)} className="flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-surface-slate">
        {expanded ? <ChevronDown className="size-3.5 shrink-0" /> : <ChevronRight className="size-3.5 shrink-0" />}
        <span className="shrink-0 font-medium">稼働履歴</span>
        <span className="min-w-0 flex-1 truncate text-text-secondary" title={activeModels.join("、")}>{error ? "取得失敗" : !data ? "取得中…" : active.length ? "実行中 " + active.length + "件 · " + activeModels.join("、") : "実行中の記録なし"}</span>
        {capacity?.limit != null ? <span className="shrink-0 text-text-secondary" title="GPT dots VM の使用枠">VM {capacity.busy ?? "?"}/{capacity.limit}</span> : null}
      </button> : null}
      {workspace || expanded ? <div id="aoidots-inline-history" className={workspace ? "min-h-0 flex-1 overflow-y-auto px-4 py-5 lg:px-8" : "max-h-[32dvh] overflow-y-auto overscroll-contain border-t border-border px-3 py-2"}>
        {workspace ? <div className="mb-5 flex flex-wrap items-center gap-3"><h2 className="flex min-w-0 flex-1 items-center gap-2 text-lg font-semibold">{presentation === "agents" ? <Activity className="size-5 text-text-secondary" /> : <Clock3 className="size-5 text-text-secondary" />}{presentation === "agents" ? "エージェント" : "タイムライン"}</h2><label className="flex items-center gap-2 text-xs text-text-secondary">Job<AppSelect aria-label="Jobで絞り込む" value={jobScope} onValueChange={setJobScope} className="max-w-64 rounded border border-border bg-background px-2 py-1.5 text-foreground"><option value="">すべて</option>{[...jobNames].map(([id, name]) => <option key={id} value={id}>{name}</option>)}</AppSelect></label></div> : null}
        <div className="mb-2 flex items-center justify-between gap-2">
          <span className="text-text-secondary">実行 {runs.length}件 · JST</span>
          <div aria-label="表示期間" className="flex gap-1">{(["1h", "24h"] as const).map((item) => <button key={item} type="button" aria-pressed={range === item} onClick={() => { if (range !== item) { setData(null); setRange(item); } }} className={range === item ? "rounded bg-primary px-2 py-1 text-primary-foreground" : "rounded px-2 py-1 hover:bg-surface-slate"}>{item}</button>)}</div>
        </div>
        {error ? <p role="alert">取得できませんでした: {error}</p> : !data ? <p role="status">読み込み中…</p> : null}
        {data?.truncated ? <p className="text-warning">表示件数の上限に達しています。</p> : null}
        {workspace && presentation === "agents" ? <div className="space-y-1" data-testid="aoidots-workspace-agents">
          <div className="mb-3 flex items-center gap-2 text-xs text-text-secondary"><Radio className="size-4 text-primary" />実行中の記録 {active.length}件{capacity?.limit != null ? " · GPT dots VM " + (capacity.busy ?? "?") + "/" + capacity.limit : ""}</div>
          {active.map(run => <article key={run.id} className="border-b border-border-subtle px-2 py-3 last:border-0"><div className="flex flex-wrap items-center gap-x-3 gap-y-1"><span className="size-2 rounded-full bg-primary" /><span className="font-medium">{run.agent_name || run.assignment || run.role || "担当不明"}</span><span className="text-xs text-primary">{modelLabel(run)}</span><span className="text-xs text-text-secondary">{run.executor || run.provider || ""}</span></div><p className="ml-5 mt-1 text-xs text-text-secondary">{run.job_id ? jobNames.get(run.job_id) || run.title || "Job" : run.title || "窓口処理"} · {run.step_title || run.role || run.assignment || "工程不明"} · {dateLabel(run.started_at)} 開始</p><div className="ml-5"><RunDetails run={run} /></div></article>)}
          {data && !active.length ? <p className="py-6 text-center text-sm text-text-secondary">実行中の記録はありません。</p> : null}
        </div> : null}
        {presentation !== "agents" && validRange && lanes.length ? <div data-testid="aoidots-timeline-chart" className={workspace ? "mb-6 space-y-2 rounded-md border border-border-subtle p-3 lg:p-5" : "mb-3 space-y-1"}>
          <div className="ml-[38%] flex justify-between text-[10px] text-text-secondary">{[0, 0.5, 1].map((fraction) => <span key={fraction}>{formatter.format(new Date(start + (end - start) * fraction)).split(" ").at(-1)} JST</span>)}</div>
          {lanes.map((lane) => <div key={lane[0].id} className="flex items-center gap-2" data-testid="aoidots-timeline-lane">
            <span className="w-[36%] shrink-0 truncate text-text-secondary" title={modelLabel(lane[0]) + " / " + show(lane[0].executor)}>{workspace ? <><span className="block truncate text-foreground">{lane[0].agent_name || lane[0].assignment || lane[0].role || "担当不明"}</span><span className="block truncate text-[11px]">{modelLabel(lane[0])}</span></> : lane[0].model_source === "provider_response" ? lane[0].model ?? "モデル不明" : modelLabel(lane[0])}</span>
            <div className="min-w-0 flex-1 space-y-0.5">
              {(workspace ? packTimelineLane(lane, end) : [lane]).map((track, i) => <div key={i} className={"relative overflow-hidden rounded bg-surface-slate " + (workspace ? "h-7" : "h-4")} style={workspace ? { backgroundImage: "linear-gradient(to right, var(--border-subtle) 1px, transparent 1px)", backgroundSize: "25% 100%" } : undefined}>
                {track.map((run) => {
                  const left = percent(runTime(run));
                  const right = percent(runEnd(run, end));
                  const width = Math.max(right - left, 0.5);
                  const label = [run.title, run.step_title, modelLabel(run), runStatus(run), dateLabel(run.started_at), dateLabel(run.ended_at)].filter(Boolean).join(" · ");
                  const className = "absolute inset-y-0 min-w-0.5 rounded " + (run.stale ? "bg-muted-foreground" : statusClass(run.status));
                  const style = { left: Math.min(left, 99.5) + "%", width: width + "%" };
                  return workspace ? <button key={run.id} type="button" aria-label={label} title={label} aria-pressed={focusedRunId === run.id} onClick={() => setFocusedRunId(run.id)} className={className + " flex items-center overflow-hidden px-0.5 text-left text-[10px] font-medium text-background hover:brightness-110 aria-pressed:ring-2 aria-pressed:ring-inset aria-pressed:ring-white/80"} style={style}>{width >= 10 ? <span className="truncate px-1">{run.step_title || run.title || runStatus(run)}</span> : null}</button>
                    : <span key={run.id} role="img" aria-label={label} title={label} className={className} style={style} />;
                })}
              </div>)}
            </div>
          </div>)}
        </div> : null}
        {workspace && presentation === "timeline" && focusedRun ? <article className="mb-5 rounded-md border border-border-subtle bg-surface-container-low px-4 py-3"><div className="flex items-center justify-between gap-2"><span className="font-semibold">{focusedRun.step_title || focusedRun.title || "実行記録"}</span><button type="button" aria-label="選択した実行記録を閉じる" onClick={() => setFocusedRunId(null)}><X className="size-4 text-text-secondary" /></button></div><p className="mt-1 text-xs text-text-secondary">{focusedRun.title} · {focusedRun.agent_name || focusedRun.role || "担当不明"} · {modelLabel(focusedRun)} · {runStatus(focusedRun)}</p><RunDetails run={focusedRun} /></article> : null}
        {data && !runs.length ? <p className="text-text-secondary">実行履歴はありません。</p> : null}
        {presentation !== "agents" ? jobs.map((job) => <details key={job[0].job_id ?? job[0].task_id ?? job[0].id} className="border-t border-border py-1.5" data-testid="aoidots-timeline-job">
          <summary className="cursor-pointer break-words font-medium">{job[0].title || "仕事名不明"} <span className="font-normal text-text-secondary">· {job.length}件{job.some(activeRun) ? " · 実行中" : ""}</span></summary>
          {job.map((run) => <div key={run.id} className="ml-3 border-t border-border-subtle py-1.5">
            <div className="flex flex-wrap items-baseline gap-x-2"><span className="text-text-secondary">{Number.isFinite(runTime(run)) ? dateLabel(run.started_at) : "開始時刻不明"}</span><span className="break-all font-medium">{modelLabel(run)}</span>{workspace && run.step_title ? <span className="text-text-secondary">{run.step_title}</span> : null}<span>{runStatus(run)} {durationLabel(run)}</span></div>
            <RunDetails run={run} />
          </div>)}
        </details>) : null}
        {data?.roles?.length || data?.candidates?.length ? <details className="border-t border-border py-1.5 text-text-secondary"><summary className="cursor-pointer">設定・候補（実績とは別）</summary>
          {data.roles?.map((role) => <div key={role.role} className="break-words py-1">{role.role} · {role.mode} · {show(role.configured.model)} / {show(role.configured.effort)} / {show(role.configured.executor)}</div>)}
          {data.candidates?.map((candidate) => <div key={candidate.id} className="break-words py-1">{candidate.label} · {candidate.enabled ? "有効" : "無効"} · {show(candidate.model)} / {show(candidate.effort)} / {show(candidate.executor)}<div>性能点: {candidate.score ?? "未採点"} · 同時実行: {candidate.concurrency}</div></div>)}
        </details> : null}
      </div> : null}
    </section>
  );
}
