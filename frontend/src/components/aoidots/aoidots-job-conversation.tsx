"use client";

import Link from "next/link";
import { useMemo, useState } from "react";
import useSWR from "swr";
import { ArrowLeft, CheckCircle2, ChevronRight, ClipboardList, ExternalLink, ListChecks, Loader2, MessageCircle, RefreshCcw, Terminal, SlidersHorizontal } from "lucide-react";
import { JobCard } from "@/components/jobs/job-views";
import { AppSelect } from "@/components/ui/app-select";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { ParticipantAvatar, RouteChain } from "@/components/jobs/conversation/conversation-bubbles";
import { ConversationDetailPane } from "@/components/jobs/conversation/conversation-detail-pane";
import { ENTRY_KIND_LABELS, formatJstDateTime } from "@/components/jobs/conversation/types";
import { jobsApi, loadJobAudit, type ConversationEntry, type Job, type JobStep, type JobConversation, type JobAttemptTranscript } from "@/lib/jobs-api";
import { attemptStatusLabel, jobStatusLabel, readableStepTitle, stepKindLabel, stepStatusLabel } from "@/lib/job-display";
import { ModelIdentity, ReadableBody, ReviewFindings, TranscriptContent } from "@/components/jobs/conversation/conversation-content";

const ACTIVE = new Set(["queued", "running", "waiting_human", "waiting_child"]);
const REFRESH_MS = 5000;
const PAGE_SIZE = 60;

/** A child card opens its own subtree, not the older siblings of that job. */
export function scopedConversationEntries(data: JobConversation, jobId: string): ConversationEntry[] {
  if (data.job.id === jobId) return data.entries;
  const ids = new Set([jobId]);
  let changed = true;
  while (changed) {
    changed = false;
    for (const entry of data.entries) {
      if (entry.child && ids.has(entry.job_id) && !ids.has(entry.child.job_id)) {
        ids.add(entry.child.job_id);
        changed = true;
      }
    }
  }
  return data.entries.filter((entry) => ids.has(entry.job_id) || entry.child?.job_id === jobId);
}

function AttemptLog({ jobId, attemptId, active }: { jobId: string; attemptId: string; active: boolean }) {
  const [after, setAfter] = useState(0);
  const query = useSWR<JobAttemptTranscript>(
    ["aoidots-live-attempt", jobId, attemptId, after],
    () => jobsApi.attemptTranscript(jobId, attemptId, { detail: "full", limit: 200, after }),
    { refreshInterval: active ? REFRESH_MS : 0, shouldRetryOnError: false },
  );
  const data = query.data;
  return (
    <div className="mt-2 space-y-2 border-t pt-2 text-xs" data-testid="aoidots-attempt-log">
      {query.isLoading ? <p className="text-muted-foreground">実行記録を読み込み中…</p> : null}
      {query.error ? <p role="alert">実行記録を読み込めませんでした。 <button type="button" className="text-primary underline" onClick={() => void query.mutate()}>再取得</button></p> : null}
      {data ? <TranscriptContent data={data} /> : null}
      <div className="flex gap-3">
        {after > 0 ? <button type="button" className="text-primary underline" onClick={() => setAfter(0)}>最初の記録へ</button> : null}
        {data && (data.items?.length ?? 0) >= 200 && data.next_after > after ? <button type="button" className="text-primary underline" onClick={() => setAfter(data.next_after)}>続きの記録</button> : null}
      </div>
    </div>
  );
}

const live = new Set(["running", "claimed"]);
const attention = new Set(["failed", "dead_letter", "blocked", "uncertain", "awaiting_approval"]);
type ViewTab = "conversation" | "steps" | "logs" | "reviews" | "actions";
const tabs = [
  // 中央の「会話」（AoiDots との会話）と区別する。
  { id: "conversation", label: "Jobの会話", icon: MessageCircle },
  { id: "steps", label: "工程", icon: ListChecks },
  { id: "logs", label: "実行ログ", icon: Terminal },
  { id: "reviews", label: "レビュー", icon: ClipboardList },
  { id: "actions", label: "操作", icon: SlidersHorizontal },
] as const;

function StatusPill({ status }: { status: string }) {
  const tone = status === "succeeded" ? "text-success bg-success/10" : live.has(status) ? "text-primary bg-primary/10" : attention.has(status) ? "text-warning bg-warning/10" : "text-muted-foreground bg-muted";
  return <span className={"shrink-0 rounded-full px-2 py-0.5 text-[10px] font-medium " + tone}>{stepStatusLabel(status)}</span>;
}

function currentSteps(job?: Job) {
  const generation = job?.plan_generation ?? 0;
  return (job?.steps ?? []).filter((step) => step.plan_generation == null || step.plan_generation === generation);
}

function JobTimingDetails({ job }: { job: Job }) {
  const attempts = job.steps.flatMap(step => [...(step.attempts ?? []), ...(step.current_attempt ? [step.current_attempt] : [])]);
  const starts = attempts.map(attempt => Date.parse(attempt.started_at ?? "")).filter(Number.isFinite);
  const first = starts.length ? Math.min(...starts) : null;
  const format = (value?: string | null) => value && Number.isFinite(Date.parse(value)) ? new Intl.DateTimeFormat("ja-JP", { timeZone: "Asia/Tokyo", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(new Date(value)) : "不明";
  return <details className="mt-2 text-[11px] text-muted-foreground">
    <summary className="cursor-pointer hover:text-foreground">時刻・作業先</summary>
    <dl className="mt-1 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
      <dt>作成</dt><dd>{format(job.created_at)}</dd>
      <dt>初回実行（記録上）</dt><dd>{format(first != null ? new Date(first).toISOString() : null)}</dd>
      <dt>最終更新</dt><dd>{format(job.updated_at)}</dd>
      {job.workspace?.repo_path && <><dt>作業先</dt><dd className="break-all">{job.workspace.repo_path}</dd></>}
      {job.workspace?.branch && <><dt>ブランチ</dt><dd className="break-all">{job.workspace.branch}</dd></>}
    </dl>
  </details>;
}

function WorkOverview({ job }: { job: Job }) {
  const steps = currentSteps(job);
  const done = steps.filter((step) => step.status === "succeeded").length;
  const running = steps.filter((step) => live.has(step.status)).length;
  const failed = steps.filter((step) => attention.has(step.status)).length;
  const waiting = steps.length - done - running - failed;
  return <div className="rounded-md border border-border bg-card p-3" data-testid="aoidots-work-overview">
    <div className="flex items-center justify-between gap-2 text-xs"><span className="font-medium">工程の進捗</span><span className="tabular-nums text-muted-foreground">{done} / {steps.length} 完了</span></div>
    <div className="mt-2 flex h-2 overflow-hidden rounded-full bg-muted" role="img" aria-label={done + " / " + steps.length + " 工程完了、" + running + "工程実行中、" + failed + "工程要対応"}>
      {steps.length ? <>
        <div className="bg-emerald-500" style={{ width: (done / steps.length * 100) + "%" }} />
        <div className="bg-primary" style={{ width: (running / steps.length * 100) + "%" }} />
        <div className="bg-amber-500" style={{ width: (failed / steps.length * 100) + "%" }} />
      </> : null}
    </div>
    <dl className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs">
      {[["完了", done, "text-success"], ["実行中", running, "text-primary"], ["待機等", waiting, "text-muted-foreground"], ["要対応", failed, "text-warning"]].map(([label, n, color]) => <div key={label} className="flex items-baseline gap-1"><dt className="text-muted-foreground">{label}</dt><dd className={"font-semibold tabular-nums " + color}>{n}</dd></div>)}
    </dl>
    <JobTimingDetails job={job} />
  </div>;
}

/** 工程の表示名。英字の内部キー（plan・impl_import など）は出さず、「工程 n · 種類」で示す。 */
function stepDisplayTitle(step: JobStep, steps: JobStep[]) {
  const readable = readableStepTitle(step.title);
  if (readable) return readable;
  const index = steps.findIndex(other => other.id === step.id);
  return (index >= 0 ? "工程 " + (index + 1) + " · " : "") + stepKindLabel(step.kind);
}

function StepRow({ step, steps, assignee, onLog }: { step: JobStep; steps: JobStep[]; assignee?: string; onLog: () => void }) {
  const a = step.current_attempt;
  const dependencies = (step.depends_on ?? []).map((id) => steps.find((x) => x.id === id)).filter((x): x is JobStep => Boolean(x)).map((x) => stepDisplayTitle(x, steps));
  return <article className="min-w-0 border-b border-border px-3 py-2.5 last:border-b-0" data-testid="aoidots-step-row">
    <div className="flex items-start gap-2"><div className="min-w-0 flex-1"><p className="text-xs text-muted-foreground">{stepKindLabel(step.kind)}{assignee ? " · " + assignee : ""}</p><p className="mt-0.5 text-[13px] font-medium [overflow-wrap:anywhere]">{stepDisplayTitle(step, steps)}</p></div><StatusPill status={step.status} /></div>
    {a ? <div className="mt-2"><ModelIdentity provider={a.provider} model={a.model} effort={a.effort} executor={a.executor} unknown /></div> : null}
    {dependencies.length ? <details className="mt-1 text-[11px] text-muted-foreground"><summary className="cursor-pointer">依存工程 {dependencies.length}件</summary><ul className="mt-1 list-disc pl-4">{dependencies.map((title, i) => <li key={i}>{title}</li>)}</ul></details> : null}
    {step.waiting_reason ? <p className="mt-1 text-xs font-medium text-foreground">{({dependencies:"依存工程の完了待ち", human:"回答待ち", child:"委任先の完了待ち", resource:"実行リソース待ち"} as Record<string,string>)[step.waiting_reason] || step.waiting_reason}</p> : null}
    {a?.id ? <button type="button" className="mt-2 text-xs text-primary" onClick={onLog}>実行ログを確認 <ChevronRight className="inline size-3" /></button> : null}
  </article>;
}

function Attempts({ job, onlyRunning, selectedStep, setSelectedStep, open }: { job: Job; onlyRunning?: boolean; selectedStep: string | null; setSelectedStep: (id: string | null) => void; open: boolean }) {
  const allSteps = currentSteps(job);
  const steps = allSteps.filter((step) => onlyRunning ? live.has(step.status) && step.current_attempt?.id : step.current_attempt?.id || step.attempts?.length);
  const [attemptId, setAttemptId] = useState<string | null>(null);
  if (!steps.length) return onlyRunning ? null : <p className="rounded-lg border p-3 text-xs text-muted-foreground">実行された工程はまだありません。</p>;
  return <section className="space-y-2" aria-label={onlyRunning ? "現在の実行" : "工程ごとの実行記録"}>
    {onlyRunning ? <h3 className="text-[11px] font-medium text-muted-foreground">現在動いている担当</h3> : null}
    {steps.map((step) => {
      const attempts = step.attempts?.length ? step.attempts.slice().reverse() : step.current_attempt?.id ? [{ ...step.current_attempt, id: step.current_attempt.id }] : [];
      const expanded = selectedStep === step.id;
      const selected = attempts.find((a) => a.id === attemptId) ?? attempts[0];
      const latest = step.current_attempt ?? attempts[0];
      return <div key={step.id} className={"rounded-lg border bg-card p-2.5 " + (live.has(step.status) ? "border-primary/35" : "")}>
        <button type="button" className="flex w-full items-start gap-2 text-left" aria-expanded={expanded} onClick={() => { setSelectedStep(expanded ? null : step.id); setAttemptId(null); }}>
          <span className={"mt-1.5 size-2 shrink-0 rounded-full " + (live.has(step.status) ? "animate-pulse bg-primary" : "bg-muted-foreground/50")} aria-hidden="true" />
          <span className="min-w-0 flex-1 text-xs">
            <span className="font-medium [overflow-wrap:anywhere]">{live.has(step.status) ? "実行中：" : ""}{stepDisplayTitle(step, allSteps)}</span>
            <span className="mt-0.5 block text-muted-foreground">{onlyRunning ? "実行ログを表示" : attempts.length + " 回の試行"}</span>
          </span>
          <StatusPill status={step.status} />
          <ChevronRight className={"size-4 shrink-0 text-muted-foreground " + (expanded ? "rotate-90" : "")} />
        </button>
        {latest ? <div className="ml-4 mt-1.5"><ModelIdentity provider={latest.provider} model={latest.model} effort={latest.effort} executor={latest.executor} unknown /></div> : null}
        {expanded && selected && open ? <>
          {attempts.length > 1 ? <div className="mt-2 space-y-1" aria-label="試行を選択">
            {attempts.map((a, i) => <button key={a.id} type="button" aria-pressed={a.id === selected.id} onClick={() => setAttemptId(a.id)} className={"w-full rounded-md border px-2 py-1.5 text-left " + (a.id === selected.id ? "border-primary/60 bg-primary/5" : "border-border/60")}>
              <span className="mb-1 flex justify-between gap-1 text-xs"><span>試行 {a.number ?? attempts.length - i}</span><span>{attemptStatusLabel(a.status || "")}</span></span>
              <ModelIdentity provider={a.provider} model={a.model} effort={a.effort} executor={a.executor} unknown />
              {a.error_message ? <span className="mt-1 block line-clamp-2 text-[11px] text-muted-foreground">{a.error_message}</span> : null}
            </button>)}
          </div> : null}
          <AttemptLog key={selected.id} jobId={job.id} attemptId={selected.id} active={selected.status === "running"} />
        </> : null}
      </div>;
    })}
  </section>;
}

function PlanOutline({ entry }: { entry: ConversationEntry }) {
  const steps = entry.plan_steps ?? [];
  if (!steps.length) return null;
  return <details className="rounded-md border border-border/70 bg-background/40 px-2.5 py-2">
    <summary className="cursor-pointer text-xs font-medium">計画された工程 {steps.length}件</summary>
    <ol className="mt-2 space-y-2">
      {steps.map((step, idx) => <li key={idx} className="flex items-start gap-2 text-xs"><span className="flex size-5 shrink-0 items-center justify-center rounded-full bg-muted tabular-nums text-[10px]">{idx + 1}</span><span className="min-w-0 flex-1 [overflow-wrap:anywhere]">{readableStepTitle(step.title) ?? "工程 " + (idx + 1)}{step.assignee ? <span className="mt-0.5 block text-[10px] text-muted-foreground">{step.assignee}</span> : null}</span></li>)}
    </ol>
  </details>;
}

function EntryCard({ entry, participants, onSelect }: { entry: ConversationEntry; participants: JobConversation["participants"]; onSelect: () => void }) {
  const from = participants.find((p) => p.key === entry.from);
  const to = entry.to === "all" ? "全員" : participants.find((p) => p.key === entry.to)?.name;
  const isReview = entry.kind === "verdict";
  const isIncomplete = entry.kind === "incomplete";
  const headline = isIncomplete ? "残作業" : entry.kind === "output" ? (entry.status && entry.status !== "succeeded" ? "途中結果" : "作業結果") : ENTRY_KIND_LABELS[entry.kind] ?? entry.kind;
  const tone = isReview ? entry.verdict === "approved" ? "text-emerald-600 dark:text-emerald-400 bg-emerald-500/10" : "text-warning bg-warning/10" : isIncomplete ? "text-amber-600 dark:text-amber-400 bg-amber-500/10" : entry.kind === "instruction" || entry.kind === "plan" ? "text-primary bg-primary/10" : "text-muted-foreground bg-muted";
  return <article className="flex min-w-0 items-start gap-2.5" data-testid={"aoidots-conversation-entry-" + entry.kind}>
    <ParticipantAvatar participant={from} size={36} />
    <div className="min-w-0 flex-1">
      <div className="mb-1 flex flex-wrap items-baseline gap-x-1.5 gap-y-0.5 text-[11px] text-muted-foreground">
        <b className="text-[13px] font-semibold text-foreground">{from?.name ?? "システム"}</b>
        {to ? <span className="rounded-[5px] bg-primary/10 px-1.5 py-0.5 text-xs text-primary">@{to}</span> : null}
        <time className="ml-auto tabular-nums">{formatJstDateTime(entry.at)}</time>
      </div>
      <div className="space-y-2 rounded-[8px] bg-surface-container-low/50 px-3 py-2.5 text-sm leading-relaxed">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className={"rounded-full px-2 py-0.5 text-[11px] font-medium " + tone}>{isReview || entry.flags?.includes("team_message") ? entry.headline : headline}</span>
          {entry.kind === "output" && entry.status ? <StatusPill status={entry.status} /> : null}
          {entry.kind === "verdict" && entry.verdict === "changes_requested" && entry.step?.title ? <span className="text-[10px] text-muted-foreground">修正指摘</span> : null}
        </div>
        {readableStepTitle(entry.step?.title) && entry.kind !== "plan" ? <p className="text-[12px] font-medium leading-relaxed [overflow-wrap:anywhere]">{readableStepTitle(entry.step?.title)}</p> : null}
        {entry.route ? <ModelIdentity provider={entry.route.provider} model={entry.route.model} effort={entry.route.effort} executor={entry.route.executor_label} unknown /> : null}
        <ReadableBody body={entry.body} verbatim={entry.flags?.includes("team_message")} />
        {entry.kind === "plan" ? <PlanOutline entry={entry} /> : null}
        {isReview ? <ReviewFindings entry={entry} /> : null}
        {entry.route_changes?.length ? <RouteChain hops={entry.route_changes} /> : null}
        {entry.progress?.total ? <p className="text-[11px] text-muted-foreground">発言 {entry.progress.messages} · コマンド {entry.progress.commands} · ツール {entry.progress.tools}</p> : null}
        {entry.files?.length ? <p className="text-xs text-muted-foreground">成果物 {entry.files.length}件</p> : null}
        <button type="button" className="inline-flex items-center gap-1 text-[11px] font-medium text-primary hover:underline" onClick={onSelect} aria-label={(entry.body ? entry.body.slice(0, 90) + " の" : "") + "詳細を表示"}>詳細を見る <ChevronRight className="size-3" /></button>
      </div>
    </div>
  </article>;
}

function isSpokenEntry(entry: ConversationEntry) {
  if (entry.kind === "verdict") return Boolean(entry.verdict || entry.body || entry.items?.length);
  if (entry.kind === "instruction") return !["pending", "waiting", "cancelled"].includes(entry.status ?? "") || Boolean(entry.route);
  if (entry.flags?.includes("team_message")) return true;
  return ["plan", "instruction", "output", "incomplete", "question", "answer", "amendment", "result", "end", "rework", "child", "verdict"].includes(entry.kind);
}

/** Compact read-only job conversation, without replacing the resident chat or its draft. */
export function AoiDotsJobConversation({ jobId, title, open, onBack, onFullPage, initialTab = "conversation", workspace = false }: {
  jobId: string;
  title: string;
  open: boolean;
  onBack: () => void;
  onFullPage?: () => void;
  initialTab?: ViewTab;
  workspace?: boolean;
}) {
  const query = useSWR<JobConversation>(
    open ? ["aoidots-job-conversation", jobId] : null,
    () => jobsApi.conversation(jobId, { include_details: true }),
    { refreshInterval: (data) => open && (!data || ACTIVE.has(data.threads.find((thread) => thread.job_id === jobId)?.status ?? data.job.status)) ? REFRESH_MS : 0 },
  );
  const data = query.data;
  const participants = useMemo(() => new Map((data?.participants ?? []).map((p) => [p.key, p])), [data]);
  const [auditBusy, setAuditBusy] = useState(false);
  const [auditError, setAuditError] = useState("");
  async function downloadAudit() {
    setAuditBusy(true);
    setAuditError("");
    try {
      const audit = await loadJobAudit(jobId);
      const url = URL.createObjectURL(new Blob([audit], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = url;
      link.download = "aoidots-audit-" + jobId + ".json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      setAuditError("監査ログを取得できませんでした（所有者のみ利用可能）。");
    } finally {
      setAuditBusy(false);
    }
  }
  const auditButton = <Button type="button" variant="ghost" size="sm" className="h-7 px-1.5 text-xs" disabled={auditBusy} onClick={() => void downloadAudit()}>{auditBusy ? "取得中…" : "監査JSON"}</Button>;
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [tab, setTab] = useState<ViewTab>(initialTab);
  const [showSystem, setShowSystem] = useState(false);
  const [limit, setLimit] = useState(PAGE_SIZE);
  const [workThreadId, setWorkThreadId] = useState<string | null>(null);
  const [selectedStep, setSelectedStep] = useState<string | null>(null);
  const scoped = useMemo(() => data ? scopedConversationEntries(data, jobId) : [], [data, jobId]);
  const entries = useMemo(() => scoped.filter((e) => e.kind !== "request" && (isSpokenEntry(e) || showSystem && ["system", "route", "requeue", "stall", "plan_returned", "review_limit", "recorder"].includes(e.kind)))
    .slice().sort((a, b) => (Date.parse(b.at ?? "") || 0) - (Date.parse(a.at ?? "") || 0)), [scoped, showSystem]);
  const reviews = entries.filter((e) => e.kind === "verdict");
  const selectedEntry = scoped.find((entry) => entry.id === selectedId) ?? null;
  const thread = data?.threads.find((t) => t.job_id === jobId);
  const relevantJobs = new Set([jobId, ...scoped.filter((e) => data?.job.id === jobId || e.child?.job_id !== jobId).map((e) => e.job_id), ...scoped.flatMap((e) => e.child ? [e.child.job_id] : [])]);
  const workThreads = (data?.threads ?? []).filter((t) => relevantJobs.has(t.job_id) && t.kind !== "recorder");
  const focusJobId = workThreads.some((t) => t.job_id === workThreadId) ? workThreadId! : tab === "actions" ? jobId : workThreads.find((t) => t.status === "running")?.job_id ?? jobId;
  const jobQuery = useSWR<Job>(open && data ? ["aoidots-live-job", focusJobId] : null,
    () => jobsApi.get(focusJobId),
    { refreshInterval: (value) => open && (!value || ACTIVE.has(value.status)) ? REFRESH_MS : 0, shouldRetryOnError: false });
  const currentJob = jobQuery.data;
  const stepList = currentSteps(currentJob);
  const active = open && ACTIVE.has(thread?.status ?? data?.job.status ?? "");
  const activeCount = stepList.filter((step) => live.has(step.status)).length;
  const displayEntries = tab === "reviews" ? reviews : entries;
  const actualSignalCount = (data?.signals ?? []).filter((signal) => scoped.some((entry) => signal.jump_entry_id === entry.id) && ["warn", "bad"].includes(signal.severity)).length;
  return (
    <section className="flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden" aria-label="エージェント間の会話" data-testid="aoidots-job-conversation">
      {workspace ? <header className="flex shrink-0 flex-wrap items-center gap-x-3 gap-y-1.5 border-b border-border-subtle px-4 py-2 lg:px-6" data-testid="aoidots-job-detail-toolbar">
        {/* 題名と状態は中央ヘッダーにあるので、ここでは表示の切り替えと件数だけを出す */}
        {selectedEntry ? <Button type="button" size="sm" variant="ghost" onClick={() => setSelectedId(null)} className="h-7 gap-1 px-1.5 text-xs"><ArrowLeft className="size-3.5" />履歴に戻る</Button>
          : <nav className="flex flex-wrap items-center gap-1" aria-label="仕事の表示切り替え">
            {tabs.map(({id, label, icon: Icon}) => <button type="button" key={id} aria-pressed={tab === id} onClick={() => { setTab(id); setLimit(PAGE_SIZE); }} className={"flex min-w-0 items-center justify-center gap-1 rounded-[6px] px-2 py-1 text-xs focus-visible:outline-2 focus-visible:outline-ring " + (tab === id ? "bg-primary/10 font-semibold text-foreground" : "text-muted-foreground hover:bg-accent hover:text-foreground")}><Icon className="size-3.5 shrink-0" />{label}</button>)}
          </nav>}
        {thread || data ? <span className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
          <span className="tabular-nums">{entries.length}件のやり取り</span>
          {activeCount ? <span className="text-success tabular-nums">{activeCount}工程 実行中</span> : null}
          {actualSignalCount ? <span className="text-warning tabular-nums">注意 {actualSignalCount}件</span> : null}
          {query.isValidating ? <Loader2 className="size-3 animate-spin" aria-label="更新中" /> : null}
        </span> : null}
        <span className="ml-auto flex items-center gap-1">
          {auditButton}
          <Button type="button" variant="ghost" size="icon" className="size-7" title="再取得" aria-label="会話を再取得" onClick={() => { void query.mutate(); void jobQuery.mutate(); }}>
            <RefreshCcw className="size-3.5" />
          </Button>
          <Link href={"/operations/jobs/" + encodeURIComponent(data?.job.id ?? jobId) + "?focus=" + encodeURIComponent(jobId)} onClick={onFullPage} className="inline-flex items-center gap-1 rounded px-1 text-xs text-primary hover:underline" title="詳細画面を開く">
            詳細画面<ExternalLink className="size-3" />
          </Link>
        </span>
      </header> : <header className="shrink-0 border-b px-3 py-2.5">
        <div className="flex items-center gap-2">
          <Button type="button" size="sm" variant="ghost" onClick={selectedEntry ? () => setSelectedId(null) : onBack} className="h-7 gap-1 px-1.5 text-xs">
            <ArrowLeft className="size-3.5" />{selectedEntry ? "履歴に戻る" : "AoiDots に戻る"}
          </Button>
          <span className="flex-1" />
          {auditButton}
          <Button type="button" variant="ghost" size="icon" className="size-7" title="再取得" aria-label="会話を再取得" onClick={() => { void query.mutate(); void jobQuery.mutate(); }}>
            <RefreshCcw className="size-3.5" />
          </Button>
          <Link href={"/operations/jobs/" + encodeURIComponent(data?.job.id ?? jobId) + "?focus=" + encodeURIComponent(jobId)} onClick={onFullPage} className="inline-flex items-center gap-1 text-xs text-primary" title="詳細画面を開く">
            詳細画面<ExternalLink className="size-3" />
          </Link>
        </div>
        <div className="mt-1 text-base font-semibold leading-snug [overflow-wrap:anywhere]" title={thread?.title ?? title}>{thread?.title ?? title}</div>
        {thread || data ? <div className="mt-2 flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
          <span className="rounded-full border border-primary/30 bg-primary/5 px-2 py-0.5 text-[11px] font-medium text-primary">{thread?.status_label ?? data?.job.status_label ?? jobStatusLabel(thread?.status ?? "")}</span>
          <span>{entries.length}件のやり取り</span>
          {activeCount ? <span className="text-primary">{activeCount}工程 実行中</span> : null}
          {actualSignalCount ? <span className="text-amber-600 dark:text-amber-400">注意 {actualSignalCount}件</span> : null}
          {query.isValidating ? <Loader2 className="size-3 animate-spin" aria-label="更新中" /> : null}
        </div> : null}
        {!selectedEntry ? <nav className="mt-2 flex flex-wrap items-center gap-1" aria-label="仕事の表示切り替え">
          {tabs.map(({id, label, icon: Icon}) => <button type="button" key={id} aria-pressed={tab === id} onClick={() => { setTab(id); setLimit(PAGE_SIZE); }} className={"flex min-w-0 items-center justify-center gap-1 rounded-full px-2.5 py-1.5 text-xs focus-visible:outline-2 focus-visible:outline-ring " + (tab === id ? "bg-primary-container font-semibold text-on-primary-container" : "text-muted-foreground hover:bg-accent hover:text-foreground")}><Icon className="size-3.5 shrink-0" />{label}</button>)}
        </nav> : null}
      </header>}
      {auditError && <p role="alert" className="px-3 py-1 text-xs text-destructive">{auditError}</p>}
      {selectedEntry && data ? (
        <ConversationDetailPane rootJobId={data.job.id} signals={data.signals.filter((signal) => scoped.some((entry) => entry.id === signal.jump_entry_id))} selectedEntry={selectedEntry}
          participants={participants} onJumpSignal={(signal) => setSelectedId(signal.jump_entry_id ?? null)}
          compact active={active} />
      ) : (
        <div key={tab} className={"min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain px-3 py-3 " + (workspace ? "bg-background lg:px-6 lg:py-5" : "bg-muted/10")}>
          {query.error ? <p role="alert" className="rounded-md border p-2 text-xs text-destructive">会話を読み込めませんでした。再取得してください。</p> : null}
          {query.isLoading && !data ? <p className="flex items-center gap-2 text-xs text-muted-foreground"><Loader2 className="size-4 animate-spin" />会話を読み込み中…</p> : null}
          {data ? <>
            {tab === "steps" || tab === "logs" || tab === "actions" ? <>
              {workThreads.length > 1 ? <label className="block text-xs text-muted-foreground">表示する仕事<AppSelect aria-label="表示する仕事" className="mt-1 w-full rounded-md border bg-background p-2 text-xs text-foreground" value={focusJobId} onValueChange={(id) => { setWorkThreadId(id); setSelectedStep(null); }}>{workThreads.map((t) => <option value={t.job_id} key={t.job_id}>{t.title} · {t.status_label}</option>)}</AppSelect></label> : null}
              {jobQuery.error ? <p role="alert" className="text-xs text-destructive">工程を取得できませんでした。再取得してください。</p> : null}
              {jobQuery.isLoading ? <p className="text-xs text-muted-foreground">工程を読み込み中…</p> : null}
              {currentJob && tab !== "actions" ? <WorkOverview job={currentJob} /> : null}
              {currentJob && tab === "actions" ? <JobCard job={currentJob} refresh={() => { void query.mutate(); void jobQuery.mutate(); }} /> : null}
              {currentJob && tab === "steps" ? ([
                ["要対応", stepList.filter(step => attention.has(step.status))],
                ["実行中", stepList.filter(step => !attention.has(step.status) && live.has(step.status))],
                ["その他の工程", stepList.filter(step => !attention.has(step.status) && !live.has(step.status))],
              ] as const).map(([label, group]) => group.length > 0 && <section key={label} aria-label={label} className="space-y-1.5">
                <h3 className="flex items-center gap-2 text-sm font-medium">{label}<span className="text-xs tabular-nums text-muted-foreground">{group.length}件</span></h3>
                <div className="rounded-md border border-border bg-card">{group.map(step => <StepRow key={step.id} step={step} steps={stepList} assignee={data.participants.find(p => p.agent_id === step.assignee_agent_id)?.name} onLog={() => { setSelectedStep(step.id); setTab("logs"); }} />)}</div>
              </section>) : null}
              {currentJob && tab === "logs" ? <Attempts key={currentJob.id} job={currentJob} selectedStep={selectedStep} setSelectedStep={setSelectedStep} open={open} /> : null}
              {tab === "logs" ? <details className="rounded-md border bg-card p-2.5 text-xs"><summary className="cursor-pointer font-medium">担当の交代・再試行 ({scoped.filter((e) => e.kind === "route" || e.kind === "plan_returned").length}件)</summary><div className="mt-2 space-y-2">{scoped.filter((e) => e.kind === "route" || e.kind === "plan_returned").map((entry) => <EntryCard key={entry.id} entry={entry} participants={data.participants} onSelect={() => setSelectedId(entry.id)} />)}</div></details> : null}
            </> : <>
              {tab === "conversation" ? <>
                {currentJob ? <Attempts key={currentJob.id} job={currentJob} onlyRunning selectedStep={selectedStep} setSelectedStep={setSelectedStep} open={open} /> : null}
                <details className="rounded-md border bg-card px-2.5 py-1.5 text-xs text-muted-foreground">
                  <summary className="cursor-pointer">依頼の原文（展開）</summary>
                  <div className="mt-2 max-h-52 overflow-y-auto whitespace-pre-wrap [overflow-wrap:anywhere]">{data.job.goal}</div>
                </details>
                <div className="flex items-center justify-between gap-2 text-xs text-muted-foreground">
                  <span>担当間のやり取り · 最新順</span>
                  <label className="flex items-center gap-1"><Checkbox aria-label="システム記録" checked={showSystem} onCheckedChange={setShowSystem} />システム記録</label>
                </div>
              </> : <div className="rounded-lg border bg-card p-3 text-xs"><div className="flex items-center gap-2 font-medium"><CheckCircle2 className="size-4 text-primary" />実際に返されたレビュー結果</div><p className="mt-1 text-muted-foreground">合格 {reviews.filter((e) => e.verdict === "approved").length}件 · 差し戻し {reviews.filter((e) => e.verdict === "changes_requested").length}件</p></div>}
              {displayEntries.length === 0 ? <p className="rounded-lg border p-3 text-xs text-muted-foreground">{tab === "reviews" ? "まだレビュー結果はありません。未実行のレビューは工程タブで確認できます。" : "まだ担当間の発言は記録されていません。実行中は自動で更新されます。"}</p> : null}
              {displayEntries.slice(0, limit).map((entry) => <EntryCard key={entry.id} entry={entry} participants={data.participants} onSelect={() => setSelectedId(entry.id)} />)}
              {displayEntries.length > limit ? <Button type="button" variant="outline" size="sm" className="w-full" onClick={() => setLimit((n) => n + PAGE_SIZE)}>以前の記録を表示（残り {displayEntries.length - limit} 件）</Button> : null}
            </>}
          </> : null}
        </div>
      )}
    </section>
  );
}
