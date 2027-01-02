"use client";

import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent, type ReactNode } from "react";
import { ArrowUpRight, History, Loader2, Search, X, Paperclip, ListChecks, MessageCircle, CirclePlay, CirclePause, CircleAlert, CircleCheck, CircleStop, CircleHelp, CornerDownRight, Radio } from "lucide-react";
import { Dialog, DialogContent, DialogTitle } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Popover, PopoverContent, PopoverTitle, PopoverTrigger } from "@/components/ui/popover";
import { Approval, Question } from "@/components/jobs/job-views";
import { isOpenHumanStep, jobStatusLabel, readableStepTitle, stepStatusLabel } from "@/lib/job-display";
import type { AoiDotsJobSummary, AoiDotsStateSnapshot } from "@/lib/aoidots-api";
import { jobsApi, type JobConversation } from "@/lib/jobs-api";
import useSWR, { useSWRConfig } from "swr";
import { isOpenJob, orderedJobs } from "./aoidots-workspace-jobs";
import { dateMs, formatClock, scopedJobIds, teamEntries, TeamFeed, useWorkspaceConversations } from "./aoidots-workspace-team";
import { ActivitySummary, MiniTimeline, RunModel, formatElapsed, runProviderId, useWorkspaceTimeline, type TimelinePeriod, type Run, running } from "./aoidots-workspace-activity";
import { ProviderIcon } from "@/components/icons/provider-icons";

type JobSnapshot = { data: AoiDotsStateSnapshot | null; loading: boolean; error: string | null; historyLoading?: boolean; historyError?: boolean; onRetryHistory?: () => void };
export type WorkspaceDialog = "history" | "team" | "timeline" | null;
export type WorkspaceCenterView = "chat" | "job" | "artifacts";

const isRunningJob = (job: AoiDotsJobSummary) => job.management_state !== "paused" && job.status === "running";
export const jobAttention = (job: AoiDotsJobSummary) => Boolean(job.waiting_question || job.unanswered_questions?.length) || ["failed", "blocked", "uncertain", "dead_letter", "waiting_human", "awaiting_approval"].includes(job.status);

const FAILED_STEP = new Set(["failed", "dead_letter", "blocked", "uncertain", "awaiting_approval"]);
export function stepTone(status: string) {
  return status === "succeeded" ? "done" : status === "running" ? "running" : FAILED_STEP.has(status) ? "attention" : "pending";
}
export function ProgressSegments({ job }: { job: AoiDotsJobSummary }) {
  const total = job.total_steps, done = job.completed_steps;
  if (typeof total !== "number" || !Number.isInteger(total) || typeof done !== "number" || total <= 0) return <span className="text-[11px] text-muted-foreground">工程数未確定</span>;
  // Never guess which step ran from the aggregate completion count.
  const steps = job.step_states?.length === total ? job.step_states : null;
  const colors = { done: "bg-success", running: "bg-warning", attention: "bg-destructive", pending: "bg-muted-foreground/25" };
  const label = steps ? steps.map((step, i) => (i + 1) + " " + (readableStepTitle(step.title) ?? "工程") + "：" + stepStatusLabel(step.status)).join("、") : "工程別の状態未取得";
  return <div className="flex items-center gap-1.5">
    <div role="img" aria-label={"完了工程 " + done + " / " + total + "。 " + label} data-testid="aoidots-step-segments" className="flex h-2 min-w-0 flex-1" style={{ gap: "min(2px, " + 35 / total + "%)" }}>
      {Array.from({ length: total }, (_, i) => {
        const step = steps?.[i];
        const tone = step ? stepTone(step.status) : "pending";
        return <span key={i} data-step-tone={tone} title={step ? (i + 1) + ". " + (readableStepTitle(step.title) ?? "工程") + " · " + stepStatusLabel(step.status) : "工程別の状態未取得"} aria-hidden="true" className={"min-w-0 flex-1 rounded-full " + colors[tone]} />;
      })}
    </div>
    <span className="shrink-0 text-[11px] tabular-nums text-muted-foreground">{!steps && <span title="工程別の状態は未取得（完了数のみ）">完了 </span>}{done}/{total}</span>
  </div>;
}

function jobStateInfo(job: AoiDotsJobSummary) {
  const status = job.management_state === "paused" ? "paused" : job.status;
  const failed = ["failed", "blocked", "uncertain", "dead_letter", "waiting_human", "awaiting_approval"].includes(status);
  const stopped = ["cancelled", "canceled", "stopped", "paused"].includes(status);
  const running = isRunningJob(job);
  const pending = ["queued", "waiting_child", "waiting", "pending", "retry_wait"].includes(status);
  const Icon = running ? CirclePlay : status === "waiting_human" ? CircleHelp : failed ? CircleAlert : stopped ? CircleStop : status === "succeeded" ? CircleCheck : pending ? CirclePause : CircleHelp;
  const label = running ? "稼働中" : stopped ? (status === "paused" ? "再開予定" : status === "cancelled" || status === "canceled" ? "中止" : "停止") : status === "dead_letter" ? "再試行停止" : status === "blocked" ? "対応待ち" : status === "uncertain" ? "結果確認待ち" : status === "awaiting_approval" ? "承認待ち" : jobStatusLabel(status);
  const tone = running ? "text-success" : status === "succeeded" ? "text-muted-foreground" : status === "waiting_human" ? "text-warning" : failed ? "text-destructive" : pending ? "text-warning" : "text-muted-foreground";
  return { Icon, label, tone };
}

function JobState({ job, iconOnly = false }: { job: AoiDotsJobSummary; iconOnly?: boolean }) {
  const { Icon, label, tone } = jobStateInfo(job);
  return <span data-testid="aoidots-job-state" title={iconOnly ? label : undefined} className={"inline-flex shrink-0 items-center gap-1 text-[11px] font-medium " + tone}>
    <Icon className="size-3.5 shrink-0" role={iconOnly ? "img" : undefined} aria-label={iconOnly ? label : undefined} aria-hidden={iconOnly ? undefined : true}/>{iconOnly ? null : label}
  </span>;
}

/** 工程の表示名。英字の内部キーしか無い場合は進捗文、それも無ければ工程番号で示す（キーをそのまま出さない）。 */
export function jobStepText(job: AoiDotsJobSummary) {
  const steps = job.step_states ?? [];
  const runningIndex = steps.findIndex(step => step.status === "running");
  const failedStep = steps.find(step => FAILED_STEP.has(step.status));
  const candidates = isRunningJob(job) ? [steps[runningIndex]?.title, job.step] : [failedStep?.title, job.step];
  for (const value of candidates) { const text = readableStepTitle(value); if (text) return text; }
  if (isRunningJob(job) && job.last_progress?.trim()) return job.last_progress.trim();
  if (runningIndex >= 0) return "工程 " + (runningIndex + 1) + "/" + steps.length + " · " + stepStatusLabel("running");
  return null;
}

function questionCount(job: AoiDotsJobSummary) {
  return (job.unanswered_questions?.length ?? 0) || (job.waiting_question ? 1 : 0);
}

export function jobQueueGroups(jobs: AoiDotsJobSummary[], unreportedIds: Set<string> = new Set()) {
  const rows = orderedJobs(jobs.filter(job => job.management_state !== "review" && job.management_state !== "archived"));
  const open = rows.filter(({ job }) => job.management_state !== "paused" && (isOpenJob(job) || unreportedIds.has(job.id) || !!job.waiting_question || !!job.unanswered_questions?.length));
  const recent = rows.filter(({ job }) => job.management_state !== "paused" && !isOpenJob(job) && !unreportedIds.has(job.id) && !job.waiting_question && !job.unanswered_questions?.length)
    .sort((a, b) => (dateMs(b.job.updated_at) || 0) - (dateMs(a.job.updated_at) || 0));
  return {
    active: open.filter(({ job }) => isRunningJob(job)),
    attention: open.filter(({ job }) => !isRunningJob(job) && jobAttention(job)),
    waiting: open.filter(({ job }) => !isRunningJob(job) && !jobAttention(job)),
    paused: rows.filter(({ job }) => job.management_state === "paused"),
    recent,
  };
}

/** Fetch the actual current steps on demand; the sidebar summary has no choices. */
function JobQuestionPopover({ job, count, runningJob }: { job: AoiDotsJobSummary; count: number; runningJob: boolean }) {
  const [open, setOpen] = useState(false);
  const [notice, setNotice] = useState("");
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [approvalError, setApprovalError] = useState("");
  const approvalInFlight = useRef(false);
  const { mutate } = useSWRConfig();
  const detail = useSWR(open ? ["aoidots-sidebar-questions", job.id] : null, () => jobsApi.get(job.id), { shouldRetryOnError: false });
  const current = detail.data;
  const steps = current?.steps.filter(step => step.human_input?.automatic !== true && isOpenHumanStep(current, step)) ?? [];
  const refresh = () => {
    void detail.mutate();
    void mutate(["aoidots-live-job", job.id]);
    window.dispatchEvent(new Event("aoidots-job-questions-updated"));
  };
  const approve = async (action: () => Promise<unknown>) => {
    if (approvalInFlight.current) return;
    approvalInFlight.current = true;
    setApprovalBusy(true);
    setApprovalError("");
    try {
      await action();
      setNotice("回答を受け付けました。");
      refresh();
    } catch {
      setApprovalError("承認結果を確認できませんでした。最新の状態を確認してください。");
      refresh();
    } finally {
      approvalInFlight.current = false;
      setApprovalBusy(false);
    }
  };
  return <Popover open={open} onOpenChange={value => {
    setOpen(value);
    if (value) { setNotice(""); setApprovalError(""); }
  }}>
    <PopoverTrigger type="button" className={"relative z-10 inline-flex w-fit shrink-0 items-center gap-1 rounded px-0.5 text-[11px] font-medium text-warning hover:bg-warning/10 hover:underline focus-visible:outline-2 focus-visible:outline-ring " + (runningJob ? "" : "leading-4")} aria-label={"確認 " + count + "件"}>
      {runningJob ? <CircleHelp className="size-3" aria-hidden="true" /> : <span aria-hidden="true">·</span>}確認 {count}件
    </PopoverTrigger>
    <PopoverContent side="right" align="start" sideOffset={8} className="w-[min(30rem,calc(100vw-2rem))] max-h-[min(36rem,calc(100vh-2rem))] overflow-y-auto break-words" onClick={event => event.stopPropagation()}>
      <PopoverTitle className="text-sm">確認事項</PopoverTitle>
      <p className="text-xs text-muted-foreground">{job.title}</p>
      {detail.isLoading && <p role="status" className="text-xs text-muted-foreground">質問を取得中…</p>}
      {detail.error && <p role="alert" className="text-xs text-destructive">質問を取得できませんでした。 <button type="button" className="underline" onClick={() => void detail.mutate()}>再取得</button></p>}
      {notice && <p role="status" className="text-xs text-primary">{notice}</p>}
      {approvalError && <p role="alert" className="text-xs text-destructive">{approvalError}</p>}
      {current && !detail.error && (steps.length ? <div className="space-y-2">
        {steps.map(step => <div key={step.id} className="min-w-0">
          {step.kind === "ask_human" ? <Question job={current} step={step} refresh={refresh} compact onNotice={text => setNotice(text || "回答を受け付けました。")} /> : <Approval job={current} step={step} busy={approvalBusy} action={approve} />}
        </div>)}
      </div> : <p className="text-xs text-muted-foreground">未回答の確認事項はありません。</p>)}
    </PopoverContent>
  </Popover>;
}
function JobRow({ job, depth, selected, onSelect, compact = false, runs = [], now }: { job: AoiDotsJobSummary; depth: number; selected: boolean; onSelect: () => void; compact?: boolean; runs?: Run[]; now: number }) {
  const updated = job.updated_at ? formatClock(job.updated_at, true) : null;
  const live = isRunningJob(job);
  const paused = job.management_state === "paused";
  const attention = !paused && jobAttention(job);
  const questions = paused ? 0 : questionCount(job);
  const step = paused ? job.management_reason : jobStepText(job);
  // The newest running attempt represents the row; others are counted, never hidden silently.
  const run = runs[0];
  const begun = dateMs(run?.started_at);
  const duration = run && Number.isFinite(begun) && Number.isFinite(now) && begun <= now ? formatElapsed(now - begun) : null;
  const state = jobStateInfo(job);
  const rowClass = "relative flex w-full min-w-0 flex-col rounded-[7px] pr-2 text-left focus-visible:outline-2 focus-visible:outline-ring " + (selected ? "bg-primary/10 before:absolute before:inset-y-1 before:left-0 before:w-0.5 before:rounded-full before:bg-primary" : "hover:bg-accent/60");
  const indent = { paddingLeft: 8 + Math.min(depth, 3) * 10 };
  const child = depth > 0 && <CornerDownRight role="img" aria-label="子Job" className="mt-0.5 size-3.5 shrink-0 text-muted-foreground" />;
  if (compact) return <button type="button" data-testid={"aoidots-live-job-" + job.id} data-row-kind="finished" aria-pressed={selected} onClick={onSelect} className={rowClass + " py-1.5"} style={indent}>
    <span className="flex w-full min-w-0 items-center gap-1.5">
      {child}
      <span className="min-w-0 flex-1 truncate text-[13px]" title={job.title}>{job.title}</span>
      <JobState job={job} iconOnly={job.status === "succeeded"} />
      {updated && <span className="shrink-0 text-[11px] tabular-nums text-muted-foreground" title={"最終更新 " + updated}>{updated}</span>}
    </span>
  </button>;
  const Row = questions > 0 ? "div" : "button";
  return <Row {...(questions > 0 ? {} : { type: "button" as const, "aria-pressed": selected, onClick: onSelect })} data-testid={"aoidots-live-job-" + job.id} data-row-kind={paused ? "paused" : live ? "running" : attention ? "attention" : "waiting"} className={rowClass + " gap-1 py-2"} style={indent}>
    {questions > 0 && <button type="button" aria-label={job.title} aria-pressed={selected} onClick={onSelect} className="absolute inset-0 z-[1] rounded-[7px] focus-visible:outline-2 focus-visible:outline-ring" />}
    <span className="flex w-full min-w-0 items-start gap-1.5">
      {child}
      <span className={"line-clamp-2 min-w-0 flex-1 text-[13px] leading-5 [overflow-wrap:anywhere] " + (live || attention ? "font-semibold" : "font-medium")} title={job.title}>{job.title}</span>
      {live ? <Radio className="mt-0.5 size-4 shrink-0 text-success" role="img" aria-label="稼働中" /> : null}
    </span>
    {live ? <>
      <span className="flex min-w-0 items-baseline gap-2 text-xs leading-4">
        <span className="min-w-0 flex-1 truncate text-foreground/85" title={step ?? job.step ?? ""}>{step ?? "工程情報なし"}</span>
        {duration && <span className="shrink-0 text-[11px] tabular-nums text-success" title="現在の実行の経過時間">{duration}</span>}
      </span>
      {(run || job.assignee) && <span className="flex min-w-0 items-center gap-1.5 text-[11px] leading-4 text-muted-foreground">
        {run && <span className="flex size-3.5 shrink-0 items-center justify-center" aria-hidden="true"><ProviderIcon id={runProviderId(run)} /></span>}
        {run?.model ? <RunModel run={run} className="min-w-0" /> : null}
        {(run?.agent_name || job.assignee) && <span className="shrink-0 truncate" title={run?.agent_name || job.assignee || ""}>{run?.model ? "· " : ""}{run?.agent_name || job.assignee}</span>}
        {runs.length > 1 && <span className="ml-auto shrink-0 tabular-nums" title={"同じJobで実行中の試行が " + runs.length + " 本あります"}>ほか {runs.length - 1} 件</span>}
      </span>}
      <ProgressSegments job={job} />
      {questions > 0 && <JobQuestionPopover job={job} count={questions} runningJob={live} />}
    </> : <span className="flex min-w-0 items-center gap-1.5 text-[11px] leading-4">
      <span className={"inline-flex min-w-0 items-center gap-1 font-medium " + state.tone}><state.Icon className="size-3.5 shrink-0" aria-hidden="true"/><span className="shrink-0">{questions > 0 ? "回答待ち" : state.label}</span></span>
      {questions > 0 ? <JobQuestionPopover job={job} count={questions} runningJob={live} /> : step ? <span className="min-w-0 truncate text-muted-foreground" title={step}>· {step}</span> : null}
      {updated && <span className="ml-auto shrink-0 tabular-nums text-muted-foreground" title={"最終更新 " + updated}>{updated}</span>}
    </span>}
  </Row>;
}

function JobList({ snapshot, selected, onSelect, onHistory, runs, now }: { snapshot: JobSnapshot; selected: AoiDotsJobSummary | null; onSelect: (job: AoiDotsJobSummary) => void; onHistory: () => void; runs: Run[]; now: number }) {
  const [query, setQuery] = useState("");
  const jobs = snapshot.data?.jobs ?? [];
  const unreported = new Set(snapshot.data?.unreported.filter(item => item.kind === "failed").map(item => item.job_id));
  const groups = jobQueueGroups(jobs, unreported);
  const normalized = query.trim().toLocaleLowerCase();
  const matches = ({ job }: { job: AoiDotsJobSummary }) => !normalized || [job.title, job.assignee, job.step].some(v => v?.toLocaleLowerCase().includes(normalized));
  const sections = [
    { label: "実行中", tone: "bg-success", rows: groups.active.filter(matches) },
    { label: "要対応", tone: "bg-destructive", rows: groups.attention.filter(matches) },
    { label: "待機", tone: "bg-warning", rows: groups.waiting.filter(matches) },
    { label: "一時停止・再開予定", tone: "bg-warning", rows: groups.paused.filter(matches) },
    { label: "最近の終了", tone: "bg-muted-foreground", rows: groups.recent.filter(matches).slice(0, normalized ? 30 : 5), compact: true },
  ];
  const openCount = groups.active.length + groups.attention.length + groups.waiting.length + groups.paused.length;
  const currentRuns = new Map<string, Run[]>();
  for (const run of runs.filter(running)) if (run.job_id) currentRuns.set(run.job_id, [...(currentRuns.get(run.job_id) ?? []), run]);
  for (const list of currentRuns.values()) list.sort((a, b) => (dateMs(b.started_at) || 0) - (dateMs(a.started_at) || 0) || a.id.localeCompare(b.id));
  return <section aria-label="進行中の仕事" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden" data-testid="aoidots-workspace-jobs">
    <div className="shrink-0 border-b border-border-subtle/70 px-3 pb-2 pt-2.5">
      <div className="mb-2 flex items-center gap-2">
        <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">Jobs <span className="ml-1 text-xs font-normal tabular-nums text-muted-foreground">{snapshot.data ? openCount : "—"}</span></h2>
        <button type="button" onClick={onHistory} className="inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-1 text-xs text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"><History className="size-3.5" />履歴</button>
      </div>
      <div className="relative"><Search className="pointer-events-none absolute left-2.5 top-2.5 size-3.5 text-muted-foreground" /><Input aria-label="仕事を検索" placeholder="仕事を検索" value={query} onChange={e => setQuery(e.target.value)} className="h-8 rounded-[7px] pl-8 text-xs" /></div>
    </div>
    <div className="min-h-0 flex-1 space-y-3 overflow-y-auto px-2 py-2">
      {snapshot.error && <p role="alert" className="px-2 py-2 text-xs text-destructive">{snapshot.error}</p>}
      {snapshot.loading && !snapshot.data && <p className="flex items-center gap-2 px-2 py-2 text-xs text-muted-foreground"><Loader2 className="size-3 animate-spin" />読み込み中…</p>}
      {!snapshot.loading && !sections.some(group => group.rows.length) && <div className="px-2 py-2 text-xs text-muted-foreground">{normalized ? <p>一致する仕事はありません。</p> : <><p>仕事の記録はありません。</p><p className="mt-1">中央の入力欄から AoiDots に頼むと、ここに進行中の仕事が並びます。</p></>}</div>}
      {snapshot.historyError && <p role="alert" className="px-2 py-1 text-xs text-destructive">終了した仕事を取得できませんでした。 <button type="button" className="underline" onClick={snapshot.onRetryHistory}>再取得</button></p>}
      {snapshot.historyLoading && <p className="px-2 py-1 text-xs text-muted-foreground">終了した仕事を取得中…</p>}
      {sections.filter(group => group.rows.length).map(group => <div key={group.label}>
        <div className="sticky top-0 z-10 flex items-center gap-1.5 bg-sidebar px-1.5 py-1.5 text-xs font-semibold text-muted-foreground"><span className={"size-1.5 rounded-full " + group.tone} />{group.label} <span className="tabular-nums">{group.rows.length}</span></div>
        <div className="space-y-0.5">{group.rows.map(({ job, depth }) => <JobRow key={job.id} job={job} depth={depth} compact={group.compact} runs={currentRuns.get(job.id)} now={now} selected={selected?.id === job.id} onSelect={() => onSelect(job)} />)}</div>
      </div>)}
    </div>
  </section>;
}

function RailResize({ side, value, min, max, onChange }: { side: "left" | "right"; value: number; min: number; max: number; onChange: (width: number) => void }) {
  const drag = useRef<{ start: number; width: number } | null>(null);
  const change = (n: number) => onChange(Math.max(min, Math.min(max, Math.round(n))));
  const stop = (event: ReactPointerEvent<HTMLDivElement>) => { drag.current = null; if (event.currentTarget.hasPointerCapture(event.pointerId)) event.currentTarget.releasePointerCapture(event.pointerId); };
  return <div role="separator" aria-label={side === "left" ? "仕事欄の幅" : "稼働状況欄の幅"} aria-orientation="vertical" aria-valuemin={min} aria-valuemax={max} aria-valuenow={value} tabIndex={0}
    className="relative z-10 hidden w-1.5 shrink-0 cursor-col-resize touch-none border-x border-transparent hover:bg-primary/40 focus-visible:bg-primary/40 lg:block"
    onPointerDown={event => { if (event.button !== 0) return; drag.current = { start: event.clientX, width: value }; event.currentTarget.setPointerCapture(event.pointerId); event.preventDefault(); }}
    onPointerMove={event => { if (drag.current) change(drag.current.width + (event.clientX - drag.current.start) * (side === "left" ? 1 : -1)); }}
    onPointerUp={stop} onPointerCancel={stop} onLostPointerCapture={() => { drag.current = null; }}
    onKeyDown={event => { if (event.key === "ArrowLeft" || event.key === "ArrowRight") { event.preventDefault(); change(value + (event.key === "ArrowRight" ? 16 : -16) * (side === "left" ? 1 : -1)); } else if (event.key === "Home" || event.key === "End") { event.preventDefault(); change(event.key === "Home" ? min : max); } }} />;
}

const LAYOUT_STORAGE = "aoidots.workspace.layout.v2";
type LayoutPreference = { left: number; right: number; agentHeight: number };
const DEFAULT_LAYOUT: LayoutPreference = { left: 290, right: 360, agentHeight: 50 };
export function parseWorkspaceLayout(raw: string | null): LayoutPreference {
  try {
    const data = JSON.parse(raw ?? "null") as Partial<LayoutPreference> | null;
    const bounded = (value: unknown, fallback: number, min: number, max: number) =>
      typeof value === "number" && Number.isFinite(value) ? Math.max(min, Math.min(max, Math.round(value))) : fallback;
    return { left: bounded(data?.left, 290, 220, 440), right: bounded(data?.right, 360, 260, 560), agentHeight: bounded(data?.agentHeight, DEFAULT_LAYOUT.agentHeight, 20, 80) };
  } catch { return DEFAULT_LAYOUT; }
}
function loadWorkspaceLayout() {
  try { return parseWorkspaceLayout(window.localStorage.getItem(LAYOUT_STORAGE)); }
  catch { return DEFAULT_LAYOUT; }
}
function SplitResize({ value, onChange }: { value: number; onChange: (value: number) => void }) {
  const drag = useRef<{ start: number; value: number; height: number } | null>(null);
  const change = (next: number) => onChange(Math.max(20, Math.min(80, Math.round(next))));
  return <div role="separator" aria-label="タイムラインとエージェント間の会話の高さ" aria-orientation="horizontal" aria-valuemin={20} aria-valuemax={80} aria-valuenow={value} tabIndex={0}
    className="relative z-10 h-1.5 shrink-0 cursor-row-resize touch-none border-y border-border-subtle/70 hover:bg-primary/40 focus-visible:bg-primary/40"
    onPointerDown={e => { if (e.button !== 0) return; const height = e.currentTarget.parentElement?.clientHeight ?? 0; if (!height) return; drag.current = { start: e.clientY, value, height }; e.currentTarget.setPointerCapture(e.pointerId); e.preventDefault(); }}
    onPointerMove={e => { const d = drag.current; if (d) change(d.value + (e.clientY - d.start) / d.height * 100); }}
    onPointerUp={e => { drag.current = null; if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId); }}
    onPointerCancel={() => { drag.current = null; }} onLostPointerCapture={() => { drag.current = null; }}
    onKeyDown={e => { if (["ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) { e.preventDefault(); change(e.key === "Home" ? 20 : e.key === "End" ? 80 : value + (e.key === "ArrowDown" ? 5 : -5)); } }} />;
}
function JobArtifacts({ job }: { job: AoiDotsJobSummary }) {
  const result = useSWR(["aoidots-workspace-artifacts", job.id], () => jobsApi.get(job.id), { refreshInterval: isOpenJob(job) ? 10000 : 0, shouldRetryOnError: false });
  return <section className="min-h-0 flex-1 space-y-3 overflow-auto p-3" aria-label="成果物" data-testid="aoidots-workspace-artifacts">
    <h2 className="text-sm font-semibold">{job.title}</h2>
    {result.isLoading && <p className="text-xs text-muted-foreground">成果を取得中…</p>}
    {result.error && <p role="alert" className="text-xs text-destructive">成果を取得できませんでした。 <button className="underline" type="button" onClick={() => void result.mutate()}>再取得</button></p>}
    {result.data && <>
      {result.data.result_summary && <div className="whitespace-pre-wrap break-words rounded-md border border-border-subtle p-3 text-sm">{result.data.result_summary}</div>}
      <div className="divide-y divide-border-subtle rounded-md border border-border-subtle">
        {result.data.artifacts?.map(artifact => <a key={artifact.id} href={jobsApi.artifactUrl(job.id, artifact.id)} target="_blank" rel="noreferrer" className="flex items-center gap-2 px-3 py-2 text-sm text-primary hover:bg-accent/60"><Paperclip className="size-4 shrink-0"/><span className="min-w-0 flex-1 break-words">{artifact.title || artifact.kind || artifact.id}</span><ArrowUpRight className="size-3.5 shrink-0"/></a>)}
        {!result.data.artifacts?.length && <p className="px-3 py-2 text-xs text-muted-foreground">登録された成果物はありません。</p>}
      </div>
    </>}
  </section>;
}

const EMPTY_JOBS: AoiDotsJobSummary[] = [];
const EMPTY_CONVERSATIONS: JobConversation[] = [];

export function AoiDotsWorkspaceLayout({ active, snapshot, selectedJob, onSelectJob, dialog, setDialog, centerView: view, setCenterView, leftVisible, rightVisible, mobileRail, closeMobileRail, onCloseRight, children, renderHistory, renderDetail }: {
  active: boolean; snapshot: JobSnapshot; selectedJob: AoiDotsJobSummary | null; onSelectJob: (job: AoiDotsJobSummary) => void; dialog: WorkspaceDialog; setDialog: (dialog: WorkspaceDialog) => void; centerView: WorkspaceCenterView; setCenterView: (view: WorkspaceCenterView) => void;
  leftVisible: boolean; rightVisible: boolean; mobileRail: "left" | "right" | null; closeMobileRail: () => void; onCloseRight: () => void; children: ReactNode; renderHistory: ReactNode; renderDetail: (job: AoiDotsJobSummary) => ReactNode;
}) {
  const jobs = snapshot.data?.jobs ?? EMPTY_JOBS;
  const selected = jobs.find(job => job.id === selectedJob?.id) ?? selectedJob ?? jobs.find(isRunningJob) ?? jobs.find(isOpenJob) ?? null;
  const ids = useMemo(() => selected ? scopedJobIds(jobs, selected.id) : null, [jobs, selected]);
  const conversation = useWorkspaceConversations(active, jobs, selected);
  const timeline = useWorkspaceTimeline(active);
  const conversations = conversation.data?.data ?? EMPTY_CONVERSATIONS;
  const [scope, setScope] = useState<"selected" | "all">("selected");
  const effectiveScope = selected ? scope : "all";
  const rows = useMemo(() => teamEntries(conversations, effectiveScope === "selected" ? selected?.id : null, timeline.data?.runs), [conversations, effectiveScope, selected?.id, timeline.data?.runs]);
  const [layout, setLayout] = useState(loadWorkspaceLayout);
  useEffect(() => { try { window.localStorage.setItem(LAYOUT_STORAGE, JSON.stringify(layout)); } catch { /* storage may be unavailable */ } }, [layout]);
  const setLeftWidth = (left: number) => setLayout(old => ({ ...old, left }));
  const setRightWidth = (right: number) => setLayout(old => ({ ...old, right }));
  const [timelineScope, setTimelineScope] = useState<"selected" | "all">("all");
  const [period, setPeriod] = useState<TimelinePeriod>(2);
  const timelineIds = timelineScope === "selected" && selected ? ids : null;
  const centerView = active && selected ? view : "chat";
  const [focused, setFocused] = useState<string | null>(null);
  const detailHeadingRef = useRef<HTMLHeadingElement>(null);
  const left = active && leftVisible;
  const right = active && rightVisible;
  const feedProps = { rows, selected, scope: effectiveScope, setScope, loading: conversation.isLoading, failed: (conversation.data?.failed ?? 0) + (conversation.error ? 1 : 0) };
  return <div className="relative flex min-h-0 min-w-0 flex-1 overflow-hidden" data-testid="aoidots-workspace-layout">
    {active && mobileRail && <button type="button" aria-label="パネルを閉じる" onClick={closeMobileRail} className="absolute inset-0 z-20 bg-black/30 lg:hidden" />}
    {active && (left || mobileRail === "left") && <aside data-testid="aoidots-workspace-left" className={(mobileRail === "left" ? "flex " + (left ? "" : "lg:hidden ") : "hidden lg:flex ") + "absolute inset-y-0 left-0 z-30 min-h-0 shrink-0 flex-col overflow-hidden border-r border-border-subtle/70 bg-sidebar max-w-[80vw] lg:static lg:z-auto lg:max-w-[27vw]"} style={{ width: layout.left }}>
      <JobList snapshot={snapshot} selected={selected} onSelect={job => { onSelectJob(job); setFocused(null); }} onHistory={() => setDialog("history")} runs={timeline.data?.runs ?? []} now={dateMs(timeline.data?.to)} />
    </aside>}
    {left && <RailResize side="left" value={layout.left} min={220} max={440} onChange={setLeftWidth} />}
    {active && !left && <div aria-hidden="true" className="hidden shrink-0 lg:flex"><div className="max-w-[27vw]" style={{ width: layout.left }} /><div className="w-1.5 shrink-0" /></div>}
    <div key="resident" data-testid="aoidots-workspace-center" className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden">
      {active && <header className="flex min-h-11 shrink-0 flex-wrap items-end gap-x-4 border-b border-border-subtle bg-background px-4" data-testid="aoidots-center-header">
        <div className="flex min-w-0 flex-1 items-center gap-2 self-center py-2">
          <h2 className="min-w-0 truncate text-[15px] font-semibold tracking-tight" title={centerView === "chat" ? "AoiDotsとの会話" : selected?.title}>{centerView === "chat" ? "AoiDotsとの会話" : selected?.title}</h2>
          {centerView !== "chat" && selected && <JobState job={selected} />}
        </div>
        <nav aria-label="作業ビュー" className="-mb-px flex min-w-0 items-end gap-3 overflow-x-auto text-xs">
          {([{ id: "chat", label: "会話", icon: MessageCircle }, { id: "job", label: "Job詳細", icon: ListChecks }, { id: "artifacts", label: "成果物", icon: Paperclip }] as const).map(({ id, label, icon: Icon }) => <button type="button" key={id} aria-pressed={centerView === id} disabled={id !== "chat" && !selected} title={id !== "chat" && !selected ? "左で Job を選ぶと表示できます" : id !== "chat" && selected ? selected.title : undefined} onClick={() => setCenterView(id)} className={"inline-flex h-10 shrink-0 items-center gap-1.5 border-b-2 px-1.5 focus-visible:outline-2 focus-visible:outline-ring disabled:cursor-not-allowed disabled:opacity-40 " + (centerView === id ? "border-primary font-semibold text-foreground" : "border-transparent text-muted-foreground hover:text-foreground")}><Icon className="size-3.5" aria-hidden="true"/>{label}</button>)}
        </nav>
      </header>}
      <div className="min-h-0 min-w-0 flex-1 flex-col overflow-hidden" style={{ display: centerView === "chat" ? "flex" : "none" }} inert={centerView !== "chat"}>{children}</div>
      {centerView === "job" && selected && renderDetail(selected)}
      {centerView === "artifacts" && selected && <JobArtifacts job={selected} />}
    </div>
    {right && <RailResize side="right" value={layout.right} min={260} max={560} onChange={setRightWidth} />}
    {active && !right && <div aria-hidden="true" className="hidden shrink-0 lg:flex"><div className="w-1.5 shrink-0" /><div className="max-w-[34vw]" style={{ width: layout.right }} /></div>}
    {active && (right || mobileRail === "right") && <aside data-testid="aoidots-workspace-right" className={(mobileRail === "right" ? "flex " + (right ? "" : "lg:hidden ") : "hidden lg:flex ") + "absolute inset-y-0 right-0 z-30 min-h-0 shrink-0 flex-col overflow-hidden border-l border-border-subtle/70 bg-sidebar max-w-[85vw] lg:static lg:z-auto lg:max-w-[34vw]"} style={{ width: layout.right }}>
      <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
        <div className="min-h-0 overflow-y-auto overscroll-contain" style={{ flex: "0 0 " + layout.agentHeight + "%" }} data-testid="aoidots-workspace-timeline">
          <div className="sticky top-0 z-10 flex items-center gap-1.5 border-b border-border-subtle/70 bg-sidebar px-3 py-2">
            <h2 className="min-w-0 flex-1 truncate text-sm font-semibold">稼働モニター</h2>
            <button type="button" aria-label="タイムラインの詳細" onClick={() => setDialog("timeline")} className="rounded-full p-1.5 text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"><ArrowUpRight className="size-3.5" /></button>
            <button type="button" aria-label="稼働状況を閉じる" onClick={onCloseRight} className="rounded-full p-1.5 text-muted-foreground hover:bg-accent hover:text-foreground focus-visible:outline-2 focus-visible:outline-ring"><X className="size-3.5" /></button>
          </div>
          {timeline.error && <p role="alert" className="px-2.5 py-1 text-xs text-destructive">稼働状況を取得できませんでした。 <button type="button" className="underline" onClick={() => void timeline.mutate()}>再取得</button></p>}
          <MiniTimeline data={timeline.data} jobs={jobs} selected={selected} selectedIds={timelineIds} scope={timelineScope} setScope={setTimelineScope} period={period} setPeriod={setPeriod} error={Boolean(timeline.error)} onExpand={() => setDialog("timeline")} focused={focused} setFocused={setFocused} />
        </div>
        <SplitResize value={layout.agentHeight} onChange={agentHeight => setLayout(old => ({ ...old, agentHeight }))} />
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <TeamFeed {...feedProps} onExpand={() => setDialog("team")} />
        </div>
      </div>
    </aside>}
    {active && dialog && <Dialog open onOpenChange={open => { if (!open) setDialog(null); }}>
      <DialogContent size="4xl" initialFocus={dialog === "timeline" && focused ? () => detailHeadingRef.current ?? true : undefined} className="flex h-[min(80dvh,48rem)] min-h-0 flex-col overflow-hidden p-0">
        <DialogTitle className="shrink-0 border-b border-border-subtle px-4 py-3 pr-10">{dialog === "history" ? "仕事の履歴" : dialog === "team" ? "エージェント間の会話" : "実行タイムライン"}</DialogTitle>
        {dialog === "history" ? renderHistory : dialog === "team" ? <TeamFeed {...feedProps} expanded /> : dialog === "timeline" ? <div className="flex min-h-0 flex-1 flex-col overflow-auto p-4"><MiniTimeline data={timeline.data} jobs={jobs} selected={selected} selectedIds={timelineIds} scope={timelineScope} setScope={setTimelineScope} period={period} setPeriod={setPeriod} error={Boolean(timeline.error)} expanded detailHeadingRef={detailHeadingRef} focused={focused} setFocused={setFocused} />{timeline.data && <ActivitySummary data={timeline.data} />}</div> : null}
      </DialogContent>
    </Dialog>}
  </div>;
}
